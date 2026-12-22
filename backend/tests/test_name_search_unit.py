"""Pure unit tests for derived name-search data (no MongoDB required)."""

import sys
from types import SimpleNamespace

import pytest
from app.core import name_search
from app.core.name_search import (
    INDEX_NAME,
    candidate_filter,
    normalize,
    query_grams,
    search_fields,
    verification_expr,
)
from app.services import social
from bson import ObjectId


def _candidate(fields, query):
    """Python model of the Mongo candidate predicate."""
    top = candidate_filter(query)
    clauses = [{"search_grams": top["search_grams"]}, *top.get("$and", [])]
    return all(clause["search_grams"] in fields["search_grams"] for clause in clauses)


def test_normalization_is_casefold_only():
    assert normalize("ALICE") == normalize("alice") == "alice"
    assert normalize("Straße") == "strasse"
    assert normalize("ＡＢＣ") == "ａｂｃ"  # fullwidth only case-folds
    assert normalize("ＡＢＣ") != "abc"
    assert normalize("ﷺ") == "ﷺ"  # no compatibility expansion
    assert normalize("é") == "é"  # no NFC/NFKC composition
    assert normalize("é") != normalize("é")
    assert normalize("É") == "é"  # case only
    assert normalize("é") != normalize("e")  # not accent-insensitive


def test_search_fields_shape_and_bounds():
    fields = search_fields("  Alice  ")
    assert set(fields) == {"name", "search_name", "search_grams"}
    assert fields["name"] == "Alice"
    assert fields["search_name"] == "alice"
    assert fields["search_grams"] == sorted(
        {"al", "li", "ic", "ce", "ali", "lic", "ice"}
    )
    assert search_fields("x" * 128)["search_grams"] == ["xx", "xxx"]
    assert search_fields("a")["search_grams"] == []


def _all_grams(text):
    return {text[i : i + n] for n in (2, 3) for i in range(len(text) - n + 1)}


def test_maximum_expansion_stores_every_unique_gram():
    # "ﬃ" casefolds to 3 code points, the maximum expansion: 128 -> 384.
    fields = search_fields("ﬃ" * 128)
    assert fields["search_name"] == "ffi" * 128
    assert len(fields["search_name"]) == 384
    assert set(fields["search_grams"]) == _all_grams(fields["search_name"])
    # Hard ceiling of unique grams for any 384-code-point name.
    assert 383 + 382 == 765
    varied = "".join(chr(0x4E00 + i) for i in range(128)).replace("一", "ﬃ")
    fields = search_fields(varied)
    assert len(fields["search_name"]) <= 384
    assert len(fields["search_grams"]) <= 765
    assert set(fields["search_grams"]) == _all_grams(fields["search_name"])
    assert len(fields["search_grams"]) == len(set(fields["search_grams"]))
    # Queries in the expanded tail remain candidates (nothing is truncated).
    assert _candidate(fields, fields["search_name"][-5:])


@pytest.mark.parametrize(
    "name,query",
    [
        ("Alice Smith", "ice"),
        ("Alice Smith", "e s"),
        ("Alice Smith", "SMITH"),
        ("Alice Smith", "al"),
        ("Straße", "SS"),
        ("Straße", "ß"),
        ("a.b*c(d)", ".b*c("),
        ("Cost $5 $$ROOT", "$$root"),
        ("$name", "$na"),
        ("O'Brien [x]", "n [x"),
    ],
)
def test_every_substring_is_a_candidate_and_verifies(name, query):
    fields = search_fields(name)
    q = normalize(query)
    assert _candidate(fields, q)
    assert q in fields["search_name"]


def test_all_substrings_of_a_name_are_candidates():
    fields = search_fields("Ünï Cødé ﬁsh 名前テスト")
    text = fields["search_name"]
    for start in range(len(text)):
        for end in range(start + 2, len(text) + 1):
            assert _candidate(fields, text[start:end]), text[start:end]


def test_non_substring_can_be_false_positive_but_literal_check_rejects():
    # Trigrams "abc" and "bcd" both exist, but "abcd" is not a substring.
    fields = search_fields("abcxbcd")
    assert _candidate(fields, "abcd")
    assert "abcd" not in fields["search_name"]  # literal verification rejects it


def test_query_grams_are_bounded_and_sized():
    assert query_grams("ab") == ["ab"]
    assert query_grams("abc") == ["abc"]
    long = query_grams("abcdefghij" * 12)
    assert 1 <= len(long) <= name_search.MAX_QUERY_GRAMS
    assert all(len(g) == 3 for g in long)
    assert query_grams("a") == []
    with pytest.raises(ValueError):
        candidate_filter("a")


def test_candidate_filter_has_no_regex_and_no_large_all():
    text = repr(candidate_filter("abcdefghijklmnop"))
    assert "$regex" not in text and "$all" not in text and "$in" not in text
    assert candidate_filter("ab") == {"search_grams": "ab"}


def test_candidate_filter_is_first_gram_equality_plus_two_residuals():
    flt = candidate_filter("abcdefghijklmnop")
    assert isinstance(flt["search_grams"], str) and len(flt["search_grams"]) == 3
    assert len(flt["$and"]) == 2
    assert all(set(c) == {"search_grams"} for c in flt["$and"])
    assert candidate_filter("abcd") == {
        "search_grams": "abc",
        "$and": [{"search_grams": "bcd"}],
    }


def test_verification_is_literal_not_regex():
    expr = verification_expr(".*")
    assert expr == {
        "$expr": {"$gte": [{"$indexOfCP": ["$search_name", {"$literal": ".*"}]}, 0]}
    }
    assert "$regex" not in repr(expr)


@pytest.mark.parametrize(
    "query", ["$name", "$$ROOT", "$$", "$", "$search_name", "$x.y"]
)
def test_dollar_prefixed_queries_are_literals_not_field_paths(query):
    needle = verification_expr(query)["$expr"]["$gte"][0]["$indexOfCP"][1]
    assert needle == {"$literal": query}
    # The only bare field reference left in the expression is the haystack.
    assert (
        verification_expr(query)["$expr"]["$gte"][0]["$indexOfCP"][0] == "$search_name"
    )


def test_user_model_has_no_search_fields_and_stays_strict():
    from app.models.user import UserModel

    assert "search_name" not in UserModel.model_fields
    assert "search_grams" not in UserModel.model_fields
    with pytest.raises(ValueError):
        UserModel(
            _id=ObjectId(),
            name="a",
            email="a@x.com",
            password_hash="$argon2id$x",
            email_verified=False,
            disabled=False,
            auth_version=0,
            auth_serial=0,
            search_name="a",
        )


# ---- in-memory fakes -------------------------------------------------------


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *_):
        self.rows = sorted(self.rows, key=lambda r: r["_id"])
        return self

    def limit(self, n):
        self.rows = self.rows[:n]
        return self

    async def to_list(self, length=None):
        return list(self.rows)


class FakeCollection:
    def __init__(self, rows=()):
        self.rows = {row["_id"]: dict(row) for row in rows}
        self.replaced = []
        self.finds = []  # every find() query, to assert bounded/batched reads
        self.after_find = None  # hook simulating a race after a preflight read

    def find(self, query=None, projection=None):
        self.finds.append(query)
        cond = (query or {}).get("_id", {})
        gt, members = cond.get("$gt"), cond.get("$in")
        rows = [
            r
            for k, r in self.rows.items()
            if (gt is None or k > gt) and (members is None or k in members)
        ]
        snapshot = FakeCursor([dict(r) for r in rows])
        if self.after_find:
            self.after_find()
        return snapshot

    async def find_one(self, query, projection=None, session=None):
        row = self.rows.get(query["_id"])
        return dict(row) if row else None

    async def replace_one(self, query, doc, upsert=False, session=None):
        self.replaced.append(query["_id"])
        self.rows[query["_id"]] = {"_id": query["_id"], **doc}

    async def delete_one(self, query, session=None):
        self.rows.pop(query["_id"], None)


class FakeSearchCollection(FakeCollection):
    """``user_search`` fake that evaluates the orphan-id aggregation."""

    def __init__(self, rows=(), users=None):
        super().__init__(rows)
        self.users = users
        self.pipelines = []
        self.before_return = None  # hook simulating a race after the aggregate ran

    async def aggregate(self, pipeline, **kwargs):
        self.pipelines.append(pipeline)
        stages = [next(iter(stage)) for stage in pipeline]
        assert "$lookup" in stages and "$limit" in stages
        assert stages.index("$lookup") < stages.index("$limit")
        gt = pipeline[0]["$match"]["_id"]["$gt"] if stages[0] == "$match" else None
        limit = next(s["$limit"] for s in pipeline if "$limit" in s)
        ids = sorted(
            k for k in self.rows if (gt is None or k > gt) and k not in self.users.rows
        )
        rows = [{"_id": k} for k in ids[:limit]]
        if self.before_return:
            self.before_return()

        async def to_list(length=None):
            assert length is not None and length >= len(rows)  # bounded read
            return rows

        return SimpleNamespace(to_list=to_list)


class FakeDatabase(SimpleNamespace):
    def __getitem__(self, name):
        return getattr(self, name)

    async def create_collection(self, name):
        from pymongo.errors import CollectionInvalid

        raise CollectionInvalid("exists")


@pytest.fixture
def fake_auth(monkeypatch):
    calls = []

    class Auth:
        def __init__(self, database):
            pass

        async def transaction(self, operation):
            calls.append(1)
            return await operation(object())

    from app.services import auth

    monkeypatch.setattr(auth, "AuthService", Auth)
    return calls


def _search_database(users, search):
    users = FakeCollection(users)
    return FakeDatabase(users=users, user_search=FakeSearchCollection(search, users))


def _row(uid, name="x"):
    return {"_id": uid, "name": name, "search_name": name, "search_grams": []}


@pytest.mark.asyncio
async def test_rebuild_is_idempotent_current_and_removes_orphans(fake_auth):
    a, b, gone = ObjectId(), ObjectId(), ObjectId()
    database = _search_database(
        [{"_id": a, "name": "Alice"}, {"_id": b, "name": "Bob"}],
        [_row(a, "old"), _row(gone, "gone")],
    )
    first = await name_search.rebuild_search(database)
    snapshot = {k: dict(v) for k, v in database.user_search.rows.items()}
    fake_auth.clear()
    database.user_search.replaced.clear()
    second = await name_search.rebuild_search(database)
    assert first == {"written": 2, "removed": 1}
    assert second == {"written": 0, "removed": 0}
    assert fake_auth == [] and database.user_search.replaced == []
    assert set(snapshot) == {a, b}
    assert snapshot[a] == {"_id": a, **search_fields("Alice")}
    assert database.user_search.rows == snapshot


def _fresh_database(count, name="User"):
    uids = [ObjectId() for _ in range(count)]
    database = _search_database(
        [{"_id": u, "name": f"{name}{i}"} for i, u in enumerate(uids)],
        [{"_id": u, **search_fields(f"{name}{i}")} for i, u in enumerate(uids)],
    )
    return uids, database


@pytest.mark.asyncio
async def test_fresh_rows_need_no_transactions_or_writes(fake_auth):
    _, database = _fresh_database(7)
    before = {k: dict(v) for k, v in database.user_search.rows.items()}
    users_before = {k: dict(v) for k, v in database.users.rows.items()}
    result = await name_search.rebuild_search(database)
    assert result == {"written": 0, "removed": 0}
    assert fake_auth == []
    assert database.user_search.replaced == []
    assert database.user_search.rows == before
    assert database.users.rows == users_before  # canonical users untouched


@pytest.mark.asyncio
async def test_one_changed_row_needs_exactly_one_transaction(fake_auth):
    uids, database = _fresh_database(6)
    database.user_search.rows[uids[3]]["search_grams"] = ["zz"]  # stale projection
    result = await name_search.rebuild_search(database)
    assert result == {"written": 1, "removed": 0}
    assert len(fake_auth) == 1
    assert database.user_search.replaced == [uids[3]]
    assert database.user_search.rows[uids[3]] == {
        "_id": uids[3],
        **search_fields("User3"),
    }


@pytest.mark.asyncio
async def test_missing_and_extra_field_rows_are_replaced(fake_auth):
    uids, database = _fresh_database(3)
    del database.user_search.rows[uids[0]]
    database.user_search.rows[uids[1]]["legacy"] = True
    result = await name_search.rebuild_search(database)
    assert result == {"written": 2, "removed": 0}
    assert len(fake_auth) == 2
    assert "legacy" not in database.user_search.rows[uids[1]]


@pytest.mark.asyncio
async def test_unusable_user_name_deletes_row_only_when_present(fake_auth):
    bad_with_row, bad_without = ObjectId(), ObjectId()
    database = _search_database(
        [{"_id": bad_with_row, "name": "  "}, {"_id": bad_without}],
        [_row(bad_with_row)],
    )
    result = await name_search.rebuild_search(database)
    assert result == {"written": 0, "removed": 1}
    assert len(fake_auth) == 1 and not database.user_search.rows


@pytest.mark.asyncio
async def test_concurrent_rename_after_preflight_uses_newest_value(fake_auth):
    uids, database = _fresh_database(3)
    target = uids[1]
    database.users.rows[target]["name"] = "Renamed Once"  # makes the row stale

    def rename_again():
        database.users.rows[target]["name"] = "Renamed Twice"
        database.user_search.after_find = None

    database.user_search.after_find = rename_again
    result = await name_search.rebuild_search(database)
    assert result == {"written": 1, "removed": 0}
    assert database.user_search.rows[target] == {
        "_id": target,
        **search_fields("Renamed Twice"),
    }


@pytest.mark.asyncio
async def test_concurrent_delete_after_preflight_removes_row(fake_auth):
    uids, database = _fresh_database(2)
    target = uids[0]
    database.users.rows[target]["name"] = "Changed"

    def delete_user():
        database.users.rows.pop(target)
        database.user_search.after_find = None

    database.user_search.after_find = delete_user
    result = await name_search.rebuild_search(database)
    assert result == {"written": 0, "removed": 1}
    assert target not in database.user_search.rows


@pytest.mark.asyncio
async def test_user_scan_and_row_preflight_are_bounded_batches(fake_auth, monkeypatch):
    monkeypatch.setattr(name_search, "REBUILD_BATCH", 3)
    uids, database = _fresh_database(8)
    result = await name_search.rebuild_search(database)
    assert result == {"written": 0, "removed": 0} and fake_auth == []
    # 8 users / batch of 3 -> 3 full-or-partial batches plus the empty final one.
    assert len(database.users.finds) == 4
    # One $in preflight per non-empty batch, never per user, and never unbounded.
    preflights = database.user_search.finds
    assert len(preflights) == 3
    assert all(len(q["_id"]["$in"]) <= 3 for q in preflights)
    assert [i for q in preflights for i in q["_id"]["$in"]] == sorted(uids)


@pytest.mark.asyncio
async def test_orphan_cleanup_opens_transactions_only_for_orphans(fake_auth):
    valid = [ObjectId() for _ in range(5)]
    orphans = [ObjectId() for _ in range(3)]
    database = _search_database(
        [{"_id": u, "name": "User"} for u in valid],
        [
            *({"_id": u, **search_fields("User")} for u in valid),
            *(_row(u) for u in orphans),
        ],
    )
    result = await name_search.rebuild_search(database)
    assert result == {"written": 0, "removed": 3}
    # Fresh users need nothing; one deletion transaction per orphan only.
    assert len(fake_auth) == len(orphans)
    assert set(database.user_search.rows) == set(valid)


@pytest.mark.asyncio
async def test_orphan_ids_stream_in_bounded_batches(fake_auth, monkeypatch):
    monkeypatch.setattr(name_search, "REBUILD_BATCH", 2)
    valid = [ObjectId() for _ in range(3)]
    orphans = [ObjectId() for _ in range(5)]
    database = _search_database(
        [{"_id": u, "name": "User"} for u in valid],
        [_row(u) for u in [*valid, *orphans]],
    )
    assert (await name_search.rebuild_search(database))["removed"] == 5
    pipelines = database.user_search.pipelines
    assert len(pipelines) >= 3  # 5 orphans / batch of 2, plus the empty final batch
    for pipeline in pipelines:
        assert {"$limit": 2} in pipeline
        assert pipeline[-1] == {"$project": {"_id": 1}}  # only ids leave the server
        lookup = next(s["$lookup"] for s in pipeline if "$lookup" in s)
        assert lookup["from"] == "users"
    assert set(database.user_search.rows) == set(valid)


@pytest.mark.asyncio
async def test_orphan_deletion_rechecks_latest_user(fake_auth):
    raced = ObjectId()
    database = _search_database([], [_row(raced, "raced")])
    # The user appears after the aggregate ran but before the deletion tx.
    database.user_search.before_return = lambda: database.users.rows.update(
        {raced: {"_id": raced, "name": "Raced"}}
    )
    result = await name_search.rebuild_search(database)
    assert result["removed"] == 0
    assert raced in database.user_search.rows


@pytest.mark.asyncio
async def test_rebuild_retries_duplicate_key_boundedly(monkeypatch):
    from pymongo.errors import DuplicateKeyError

    uid = ObjectId()
    database = _search_database([{"_id": uid, "name": "Al"}], [])
    attempts = []

    class Auth:
        def __init__(self, database):
            pass

        async def transaction(self, operation):
            attempts.append(1)
            if len(attempts) < 3:
                raise DuplicateKeyError("dup")
            return await operation(object())

    from app.services import auth

    monkeypatch.setattr(auth, "AuthService", Auth)
    result = await name_search.rebuild_search(database)
    assert result["written"] == 1 and len(attempts) >= 3

    attempts.clear()
    database.user_search.rows.clear()  # Force a missing row; fresh rows skip writes.

    class Always(Auth):
        async def transaction(self, operation):
            attempts.append(1)
            raise DuplicateKeyError("dup")

    monkeypatch.setattr(auth, "AuthService", Always)
    with pytest.raises(DuplicateKeyError):
        await name_search.rebuild_search(database)
    assert len(attempts) == name_search.REBUILD_ATTEMPTS


@pytest.mark.asyncio
async def test_cli_sanitizes_errors_and_closes_client(monkeypatch, capsys):
    closed = []

    async def close():
        closed.append(True)

    async def boom(_):
        raise RuntimeError("mongodb://user:secret@host name=Alice")

    fake = SimpleNamespace(db=object(), close_database_connection=close)
    monkeypatch.setitem(sys.modules, "app.core.database", fake)
    monkeypatch.setattr(name_search, "rebuild_search", boom)
    assert await name_search._main() == 1
    captured = capsys.readouterr()
    assert "RuntimeError" in captured.err
    assert "secret" not in captured.err + captured.out
    assert "Alice" not in captured.err + captured.out
    assert closed == [True]


@pytest.mark.asyncio
async def test_write_and_delete_search_use_session_and_derive_fields():
    uid, tx = ObjectId(), object()
    database = FakeDatabase(user_search=FakeCollection())
    await name_search.write_search(database, uid, "Zoë", tx)
    assert database.user_search.rows[uid] == {"_id": uid, **search_fields("Zoë")}
    await name_search.delete_search(database, uid, tx)
    assert uid not in database.user_search.rows


# ---- query pipeline --------------------------------------------------------


class Capture:
    def __init__(self):
        self.calls = []

    async def aggregate(self, pipeline, **kwargs):
        self.calls.append((pipeline, kwargs))
        return SimpleNamespace(to_list=self._rows)

    async def _rows(self, length=None):
        return []


@pytest.fixture
def pipeline_env(monkeypatch):
    actor = ObjectId()

    class Access:
        def __init__(self, database):
            pass

        async def actor(self, identity, tx=None, **kwargs):
            return actor

    async def no_rows(*args, **kwargs):
        return []

    monkeypatch.setattr(social, "ResourceAccess", Access)
    monkeypatch.setattr(social.odm, "find_many", no_rows)
    database = FakeDatabase(user_search=Capture(), users=Capture())
    return actor, database


@pytest.mark.asyncio
async def test_name_search_pipeline_is_indexed_and_filters_before_limit(pipeline_env):
    actor, database = pipeline_env
    cursor = str(ObjectId())
    await social.search_people(database, ("identity",), "  AlI.  ", cursor)
    assert not database.users.calls
    pipeline, kwargs = database.user_search.calls[0]
    assert kwargs == {"hint": INDEX_NAME, "maxTimeMS": 2000}
    first = pipeline[0]["$match"]
    assert first["search_grams"] == "ali"
    assert first["$and"] == [{"search_grams": "li."}]
    assert first["$expr"]["$gte"][0]["$indexOfCP"][1] == {"$literal": "ali."}
    assert first["_id"]["$ne"] == actor and "$gt" in first["_id"]
    assert pipeline[1] == {"$sort": {"_id": 1}}
    text = repr(pipeline)
    assert "$regex" not in text
    limit = next(i for i, s in enumerate(pipeline) if "$limit" in s)
    assert limit == len(pipeline) - 2 and pipeline[limit]["$limit"] == 21
    before = repr(pipeline[:limit])
    for needed in ("social_preferences", "user_blocks", "disabled", "$name"):
        assert needed in before
    assert pipeline[-1] == {"$project": {"name": 1}}


@pytest.mark.asyncio
async def test_full_id_bypasses_optout_and_search_collection(pipeline_env):
    actor, database = pipeline_env
    target = ObjectId()
    await social.search_people(database, ("identity",), str(target))
    assert not database.user_search.calls
    pipeline, kwargs = database.users.calls[0]
    assert pipeline[0] == {"$match": {"_id": target, "disabled": False}}
    assert "social_preferences" not in repr(pipeline)
    assert "user_blocks" in repr(pipeline) and kwargs == {"maxTimeMS": 2000}
    assert await social.search_people(
        database, ("identity",), str(target), str(ObjectId())
    ) == {"items": [], "nextCursor": None}


@pytest.mark.asyncio
async def test_invalid_queries_are_rejected(pipeline_env):
    _, database = pipeline_env
    for bad in ("a", " a ", "x" * 129):
        with pytest.raises(social.AuthError):
            await social.search_people(database, ("identity",), bad)
    assert not database.user_search.calls
