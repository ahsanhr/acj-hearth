"""Private, derived substring-search data for display names.

Storage contract
----------------
Derived data lives in the separate ``user_search`` collection, never on
``users`` (older binaries reject unknown user fields) and never in public
responses. One document per user::

    {"_id": <user id>, "name": <users.name snapshot>,
     "search_name": <normalized name>, "search_grams": [<bi/trigrams>]}

The native index is ``social_substring_lookup`` on
``user_search(search_grams: 1, _id: 1)`` with simple binary collation (no
collation option; case folding is precomputed). Recommended key:
``[("search_grams", 1), ("_id", 1)]``.

Policy
------
* Text is normalized with ``str.casefold`` only. The same function is applied
  to the stored name and to the query, so matching is a literal Unicode
  case-insensitive substring match (``ß`` == ``ss``). There is no compatibility
  or accent normalization: ``é`` and ``e`` differ, as do fullwidth and ASCII
  letters. Matching is by code point, never by regex, so punctuation and
  metacharacters are always literal.
* ``search_grams`` holds ALL distinct bigrams and trigrams of the normalized
  name. ``casefold`` expands a character to at most 3 code points, so a
  128-character name yields at most 384 code points and at most
  383 + 382 = 765 distinct grams; nothing is truncated or replaced by a marker.
  A query of 2 normalized code points uses bigrams; longer queries use
  trigrams. Grams only select candidates; callers MUST verify the literal
  substring against ``search_name`` (see ``verification_expr``).
* Names shorter than 2 normalized code points can never match a query and have
  no grams.
* A two-character query is inherently unselective: every name containing that
  bigram is a candidate. Results stay bounded by the page limit and maxTimeMS.
"""

import asyncio
import sys

from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure

MIN_QUERY_CHARS = 2
MAX_QUERY_GRAMS = 3  # One indexed equality plus at most two residual grams.
INDEX_NAME = "social_substring_lookup"
COLLECTION = "user_search"
INDEX_KEY = [("search_grams", 1), ("_id", 1)]
REBUILD_BATCH = 200
REBUILD_ATTEMPTS = 3


def normalize(text: str) -> str:
    return text.casefold()


def _grams(text: str) -> list[str]:
    found = {text[i : i + n] for n in (2, 3) for i in range(len(text) - n + 1)}
    return sorted(found)


def search_fields(name: str) -> dict:
    """Derived ``user_search`` fields (everything except ``_id``) for a name."""
    name = name.strip()
    normalized = normalize(name)
    return {"name": name, "search_name": normalized, "search_grams": _grams(normalized)}


def query_grams(query: str) -> list[str]:
    """Pick up to ``MAX_QUERY_GRAMS`` evenly spaced grams from a normalized query."""
    if len(query) < MIN_QUERY_CHARS:
        return []
    size = 2 if len(query) == 2 else 3
    starts = range(len(query) - size + 1)
    count = min(MAX_QUERY_GRAMS, len(starts))
    picks = sorted(
        {starts[round(i * (len(starts) - 1) / max(count - 1, 1))] for i in range(count)}
    )
    return [query[i : i + size] for i in picks]


def candidate_filter(query: str) -> dict:
    """Index-narrowing predicate for an already-normalized query.

    The first gram is a top-level ``search_grams`` equality so the planner
    derives index bounds from it; at most two more grams are residual equality
    filters.
    """
    grams = query_grams(query)
    if not grams:
        raise ValueError("Query is too short for substring search")
    residual = [{"search_grams": gram} for gram in grams[1:]]
    return {"search_grams": grams[0], **({"$and": residual} if residual else {})}


def verification_expr(query: str) -> dict:
    """Literal (non-regex) substring check against the stored normalized name.

    The query is wrapped in ``$literal`` so a leading ``$`` is never parsed as a
    field path or variable reference.
    """
    return {
        "$expr": {"$gte": [{"$indexOfCP": ["$search_name", {"$literal": query}]}, 0]}
    }


async def write_search(database, uid, name, tx):
    """Upsert one user's derived row inside the caller's transaction."""
    await database[COLLECTION].replace_one(
        {"_id": uid}, search_fields(name), upsert=True, session=tx
    )


async def delete_search(database, uid, tx):
    await database[COLLECTION].delete_one({"_id": uid}, session=tx)


async def _ensure_collection(database):
    # Avoid implicit collection creation inside concurrent transactions.
    try:
        await database.create_collection(COLLECTION)
    except CollectionInvalid:
        pass
    except OperationFailure as exc:
        if exc.code != 48:  # NamespaceExists
            raise


async def _retry(auth, operation):
    for attempt in range(REBUILD_ATTEMPTS):
        try:
            return await auth.transaction(operation)
        except DuplicateKeyError:
            # Concurrent first upsert of the same _id; the row now exists.
            if attempt == REBUILD_ATTEMPTS - 1:
                raise
            await asyncio.sleep(0.01 * (attempt + 1))


async def _user_batch(database, last):
    """Next bounded batch of canonical ``(_id, name)`` pairs (read-only)."""
    return (
        await database.users.find({"_id": {"$gt": last}} if last else {}, {"name": 1})
        .sort("_id", 1)
        .limit(REBUILD_BATCH)
        .to_list(length=REBUILD_BATCH)
    )


async def _search_rows(database, ids):
    """Current ``user_search`` rows for one batch of ids, in ONE bounded query."""
    rows = (
        await database[COLLECTION].find({"_id": {"$in": ids}}).to_list(length=len(ids))
    )
    return {row["_id"]: row for row in rows}


def _valid_name(name) -> bool:
    return isinstance(name, str) and bool(name.strip())


async def _orphan_ids(database, last):
    """Next batch of ``user_search`` ids that currently have no user.

    The ``$lookup`` runs server-side, so only orphan ids (at most
    ``REBUILD_BATCH``) reach the client. This is a non-transactional hint; the
    deletion transaction re-checks the latest user before deleting.
    """
    pipeline = [
        *([{"$match": {"_id": {"$gt": last}}}] if last else []),
        {"$sort": {"_id": 1}},
        {"$project": {"_id": 1}},
        {
            "$lookup": {
                "from": "users",
                "let": {"uid": "$_id"},
                "pipeline": [
                    {"$match": {"$expr": {"$eq": ["$_id", "$$uid"]}}},
                    {"$project": {"_id": 1}},
                    {"$limit": 1},
                ],
                "as": "owner",
            }
        },
        {"$match": {"owner": {"$size": 0}}},
        {"$limit": REBUILD_BATCH},
        {"$project": {"_id": 1}},
    ]
    cursor = await database[COLLECTION].aggregate(pipeline)
    return [row["_id"] for row in await cursor.to_list(length=REBUILD_BATCH)]


async def rebuild_search(database) -> dict:
    """Idempotently rebuild ``user_search`` from current users.

    Memory is bounded (``REBUILD_BATCH`` users and their rows at a time). Per
    batch, one non-transactional preflight compares each expected projection
    (computed locally) with the stored row; rows that are already exact need no
    transaction and no write. Only stale/missing rows (or rows for users without
    a usable name) get their own ``AuthService.transaction`` that re-reads the
    latest user and then writes/deletes, so a concurrent create/rename/delete
    conflicts and is retried rather than overwritten with stale preflight data.
    Canonical users are never modified. Renames made by old binaries do not
    write ``user_search``; run this again after they are gone. Orphan rows
    (deleted users) are removed.

    ``written`` counts actual projection replacements (not rows checked), so an
    idempotent rerun reports ``written=0``. ``removed`` counts deleted rows.
    """
    from app.services.auth import AuthService

    auth = AuthService(database)
    await _ensure_collection(database)
    written = removed = 0

    async def sync(uid, tx):
        user = await database.users.find_one({"_id": uid}, {"name": 1}, session=tx)
        name = user.get("name") if user else None
        if _valid_name(name):
            await write_search(database, uid, name, tx)
            return "written"
        await delete_search(database, uid, tx)
        return "removed"

    async def orphan(uid, tx):
        if await database.users.find_one({"_id": uid}, {"_id": 1}, session=tx):
            return False
        await delete_search(database, uid, tx)
        return True

    last = None
    while users := await _user_batch(database, last):
        ids = [user["_id"] for user in users]
        existing = await _search_rows(database, ids)
        for user in users:
            uid, name = user["_id"], user.get("name")
            row = existing.get(uid)
            if _valid_name(name):
                if row == {"_id": uid, **search_fields(name)}:
                    continue  # Fresh: no transaction, no write.
            elif row is None:
                continue  # Nothing to project and nothing to delete.
            outcome = await _retry(auth, lambda tx, uid=uid: sync(uid, tx))
            if outcome == "written":
                written += 1
            else:
                removed += 1
        last = ids[-1]

    last = None
    while ids := await _orphan_ids(database, last):
        for uid in ids:
            if await _retry(auth, lambda tx, uid=uid: orphan(uid, tx)):
                removed += 1
        last = ids[-1]
    return {"written": written, "removed": removed}


async def _main() -> int:
    from app.core.database import close_database_connection, db

    try:
        result = await rebuild_search(db)
    except Exception as exc:  # Never echo messages: they may carry source values.
        print(f"user_search rebuild failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        await close_database_connection()
    print(
        f"user_search rebuilt: written={result['written']} removed={result['removed']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
