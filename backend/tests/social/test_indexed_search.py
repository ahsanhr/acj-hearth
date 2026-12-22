"""Regression tests for indexed partial display-name discovery.

Derived search data lives in the separate ``user_search`` collection
(``_id`` = user id plus the ``search_fields`` projection); canonical ``users``
rows never carry search fields. Database scenarios run on a real replica set.

CONTRACT (``app.core.name_search``):
  * ``normalize(text)`` is ``casefold`` only: no NFKC, no truncation.
  * ``search_fields(name) -> {"name", "search_name", "search_grams"}`` where
    ``name`` is the display-name snapshot, ``search_name`` the casefolded name
    and ``search_grams`` a list.
  * ``candidate_filter(normalized)`` / ``verification_expr(normalized)`` are the
    exact production predicates: at most three gram equality clauses, never
    ``$all``, and the literal is embedded with ``$literal`` so queries with a
    leading ``$`` stay data.
  * ``await rebuild_search(database)`` is an idempotent backfill returning
    ``written``/``removed`` counts and dropping orphan rows.
  * index ``social_substring_lookup`` on ``user_search (search_grams, _id)``
    with simple collation.
"""

import itertools
from urllib.parse import quote

from bson import ObjectId
from pymongo.asynchronous.collection import AsyncCollection
from tests.social.test_social import get, post
from tests.support.accounts import (
    ME,
    create_account,
    mutate,
)
from tests.support.auth import PASSWORD, call

INDEX = "social_substring_lookup"


def rename(http, account, name):
    result = mutate(
        http,
        payload={"name": name, "current_password": PASSWORD},
        account=account,
    )
    assert result.status_code == 200, result.text
    return result


def named(http, db, email, name):
    account = create_account(http, db, email)
    rename(http, account, name)
    return account


def found(http, searcher, query):
    result = get(http, searcher, "/users/search?q=" + quote(query))
    assert result.status_code == 200, result.text
    return [row["id"] for row in result.json()["items"]]


def search_row(http, db, account):
    return call(http, db.user_search.find_one, {"_id": account["user"]["_id"]})


def test_normalize_is_casefold_only_without_compatibility_folding_or_overflow():
    from app.core.name_search import normalize, search_fields

    for text in ("Straße", "İSTANBUL", "ǅungla", "ΣΊΣΥΦΟΣ", "$Where", "A.B"):
        assert normalize(text) == text.casefold()
    assert normalize("Straße") == "strasse"
    # NFKC would turn these into "xii", "alice" and "fi"-style ASCII; casefold
    # alone must keep compatibility characters distinct.
    assert normalize("Ⅻ") != "xii"
    assert normalize("Ａlice") != "alice"
    long = "Ab" * 500
    assert normalize(long) == long.casefold()  # no truncation or overflow

    fields = search_fields("Straße Ünal")
    assert set(fields) == {"name", "search_name", "search_grams"}
    assert fields["name"] == "Straße Ünal"
    assert fields["search_name"] == "straße ünal".casefold()
    assert isinstance(fields["search_grams"], list)


def test_query_predicates_are_bounded_and_embed_literals_safely():
    from app.core.name_search import (
        candidate_filter,
        normalize,
        verification_expr,
    )

    for query in ("zy", "qxzv", "abcdefghijkl", "$where", "$ne", "{$gt: ''}", ".*"):
        normalized = normalize(query)
        candidate = repr(candidate_filter(normalized))
        assert "$all" not in candidate
        assert candidate.count("search_grams") <= 3, candidate
        expression = repr(verification_expr(normalized))
        assert "$literal" in expression, expression
    # A long query still needs at most three index clauses.
    assert repr(candidate_filter(normalize("abcdefghijklmnop"))).count(
        "search_grams"
    ) in (1, 2, 3)
    # Operators typed by a user are carried only as literal text.
    assert "$where" in repr(verification_expr("$where"))
    assert repr(verification_expr("$where")).count("$literal") >= 1


def test_rename_maintains_separate_search_row_and_public_output_hides_it(api, account):
    from app.core.name_search import search_fields

    http, db = api
    person = named(http, db, "target@example.com", "Straße Ünal")
    row = search_row(http, db, person)
    expected = search_fields("Straße Ünal")
    assert set(row) == {"_id", "name", "search_name", "search_grams"}
    assert row["name"] == "Straße Ünal"
    assert row["search_name"] == expected["search_name"]
    assert set(row["search_grams"]) == set(expected["search_grams"])
    assert "strasse" in row["search_name"]

    stored = call(http, db.users.find_one, {"_id": person["user"]["_id"]})
    assert not [key for key in stored if key.startswith("search_")]
    assert set(stored) == set(person["user"]), "rename added derived user fields"

    uid = person["public"]["id"]
    assert found(http, account, "STRASSE") == [uid]
    assert found(http, account, "ünal") == [uid]
    result = get(http, account, "/users/search?q=strasse")
    assert set(result.json()["items"][0]) == {"id", "name", "relationship"}
    for text in (result.text, get(http, person, "/users/me").text):
        assert "search_" not in text and "grams" not in text


def test_casefolded_rename_replaces_stale_grams_and_delete_removes_row(api, account):
    http, db = api
    person = named(http, db, "target@example.com", "Quillon Marsh")
    uid = person["public"]["id"]
    assert found(http, account, "quillon") == [uid]

    rename(http, person, "Verdant Pike")
    assert found(http, account, "quillon") == []
    assert found(http, account, "marsh") == []
    assert found(http, account, "VERDANT") == [uid]
    grams = set(search_row(http, db, person)["search_grams"])
    assert "qui" not in grams and "ver" in grams
    assert (
        call(http, db.user_search.count_documents, {"_id": person["user"]["_id"]}) == 1
    )

    # A case-only rename keeps exactly one equivalent row.
    rename(http, person, "VERDANT PIKE")
    assert found(http, account, "verdant pike") == [uid]
    assert (
        call(http, db.user_search.count_documents, {"_id": person["user"]["_id"]}) == 1
    )

    deleted = http.request(
        "DELETE", ME, headers=person["headers"], json={"current_password": PASSWORD}
    )
    assert deleted.status_code == 204, deleted.text
    assert search_row(http, db, person) is None
    assert found(http, account, "verdant") == []


def test_partial_queries_are_literal_unicode_casefolded_and_verified(api, account):
    http, db = api
    names = {
        "dot": "A.B Carter",
        "plain": "AxB Carter",
        "plus": "C++ Dev",
        "false": "Abc-bcd Jones",
        "true": "Xabcd Smith",
        "banana": "Banana Split",
        "banane": "Bananx Split",
        "zy": "Zyx Ng",
        "lazy": "Lazy Dog",
        "other": "Zebra Cole",
    }
    people = {
        key: named(http, db, f"{key}@example.com", value)
        for key, value in names.items()
    }
    ids = {key: person["public"]["id"] for key, person in people.items()}

    # Two characters: prefix and interior positions, case-insensitively.
    assert set(found(http, account, "zy")) == {ids["zy"], ids["lazy"]}
    assert set(found(http, account, "ZY")) == {ids["zy"], ids["lazy"]}
    # Punctuation is literal, never a regular expression.
    assert found(http, account, "a.b") == [ids["dot"]]
    assert found(http, account, "c++") == [ids["plus"]]
    assert found(http, account, ".*") == []
    assert found(http, account, "(?i)") == []
    # All grams of "abcd" exist in "Abc-bcd" yet it is not a substring: verified out.
    assert found(http, account, "abcd") == [ids["true"]]
    # Repeated grams must still be matched positionally ("anana" in "banana").
    assert found(http, account, "anana") == [ids["banana"]]
    assert found(http, account, "ananab") == []


def test_leading_dollar_and_operator_looking_queries_are_literal(api, account):
    http, db = api
    names = {
        "money": "$Money Maker",
        "price": "Price $5 Club",
        "where": "Plain Where",
        "unicode": "Ⅻ Numeral",
        "wide": "Ａlice Wide",
        "dotted": "İstanbul Local",
        "plain": "Alice Plain",
    }
    people = {
        key: named(http, db, f"{key}@example.com", value)
        for key, value in names.items()
    }
    ids = {key: person["public"]["id"] for key, person in people.items()}

    assert found(http, account, "$money") == [ids["money"]]
    assert found(http, account, "$MONEY maker") == [ids["money"]]
    assert found(http, account, "$5") == [ids["price"]]
    assert found(http, account, "e $5 c") == [ids["price"]]
    # Operator-shaped text matches nothing; it is never evaluated.
    for query in (
        "$where",
        "$ne",
        "$gt",
        "$regex",
        "{$ne: 1}",
        "$$ROOT",
        "$search_name",
    ):
        assert found(http, account, query) == [], query

    # casefold only: Unicode case/special folding applies, compatibility does not.
    assert found(http, account, "İSTANBUL") == [ids["dotted"]]
    assert found(http, account, "ⅻ numeral") == [ids["unicode"]]
    assert found(http, account, "xii") == []
    assert found(http, account, "ＡLICE") == [ids["wide"]]
    assert found(http, account, "alice") == [ids["plain"]]


def test_hidden_blocked_disabled_and_self_are_removed_before_pagination(api, account):
    from app.core.name_search import search_fields

    http, db = api
    name = "Pager Person"
    templates = account["user"]

    def raw_users(label, count):
        rows = [
            {
                **templates,
                "_id": ObjectId(),
                "name": name,
                "email": f"{label}{index}@example.com",
            }
            for index in range(count)
        ]
        call(http, db.users.insert_many, rows)
        call(
            http,
            db.user_search.insert_many,
            [{"_id": row["_id"], **search_fields(name)} for row in rows],
        )
        return [row["_id"] for row in rows]

    # Lowest ids first so that post-limit filtering would starve the first page.
    hidden = raw_users("hidden", 12)
    call(
        http,
        db.social_preferences.insert_many,
        [
            {
                "_id": uid,
                "discoverable": False,
                "allow_friend_requests": True,
                "board_invites": "friends",
                "onboarding_completed": False,
            }
            for uid in hidden
        ],
    )
    blocked = [
        named(http, db, f"blocked{index}@example.com", name) for index in range(3)
    ]
    for person in blocked:
        assert (
            post(http, account, f"/users/{person['public']['id']}/block").status_code
            == 200
        )
    disabled = raw_users("disabled", 2)
    call(
        http,
        db.users.update_many,
        {"_id": {"$in": disabled}},
        {"$set": {"disabled": True}},
    )
    rename(http, account, name)  # the searcher's own matching row is excluded
    visible = raw_users("visible", 22)

    first = get(http, account, "/users/search?q=pager%20person").json()
    assert len(first["items"]) == 20 and first["nextCursor"]
    second = get(
        http,
        account,
        "/users/search?q=pager%20person&cursor=" + first["nextCursor"],
    ).json()
    assert len(second["items"]) == 2 and second["nextCursor"] is None
    assert [row["id"] for row in first["items"] + second["items"]] == [
        str(uid) for uid in visible
    ]


def _plan_stats(plan):
    """Find the (queryPlanner, executionStats) pair describing the initial scan."""
    if isinstance(plan, dict):
        if "executionStats" in plan and "queryPlanner" in plan:
            return plan["queryPlanner"], plan["executionStats"]
        for value in plan.values():
            found_stats = _plan_stats(value)
            if found_stats:
                return found_stats
    elif isinstance(plan, list):
        for value in plan:
            found_stats = _plan_stats(value)
            if found_stats:
                return found_stats
    return None


def test_selective_lookup_uses_search_index_and_examines_few_candidates(
    api, account, monkeypatch, record_testsuite_property
):
    from app.core.name_search import (
        candidate_filter,
        normalize,
        search_fields,
        verification_expr,
    )

    http, db = api
    syllables = ["ba", "ko", "ri", "tu", "me", "lo", "sa", "ni"]
    unrelated = [
        "".join(parts).title() for parts in itertools.product(syllables, repeat=3)
    ]
    targets = ["Aqxzv One", "Bqxzv Two", "Cqxzv Three"]
    names = unrelated + targets
    assert len(unrelated) >= 500
    users = [
        {
            **account["user"],
            "_id": ObjectId(),
            "name": name,
            "email": f"directory{index}@example.com",
        }
        for index, name in enumerate(names)
    ]
    call(http, db.users.insert_many, users)
    call(
        http,
        db.user_search.insert_many,
        [{"_id": user["_id"], **search_fields(user["name"])} for user in users],
    )
    total = call(http, db.user_search.count_documents, {})

    async def explain(command):
        return await db.command(
            {"explain": command, "verbosity": "executionStats"},
        )

    # Capture the real aggregation the endpoint sends instead of re-writing it.
    captured = []
    original_aggregate = AsyncCollection.aggregate

    async def recording(collection, pipeline, *args, **kwargs):
        if collection.database.name == db.name and collection.name == "user_search":
            options = {
                key: value
                for key, value in kwargs.items()
                if key in {"collation", "hint", "let"}
            }
            captured.append((list(pipeline), options))
        return await original_aggregate(collection, pipeline, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(AsyncCollection, "aggregate", recording)
        assert found(http, account, "QXZV") == [
            str(user["_id"]) for user in users[-len(targets) :]
        ]
    assert len(captured) == 1, "search must use exactly one user_search aggregation"
    pipeline, options = captured[0]

    normalized = normalize("QXZV")
    assert normalized == "qxzv"
    first_match = pipeline[0]["$match"]
    for key, value in {
        **candidate_filter(normalized),
        **verification_expr(normalized),
    }.items():
        assert first_match[key] == value
    assert "$all" not in repr(pipeline)
    assert "$where" not in repr(pipeline) and "$regex" not in repr(pipeline)

    plan = call(
        http,
        explain,
        {"aggregate": "user_search", "pipeline": pipeline, "cursor": {}, **options},
    )
    planner, stats = _plan_stats(plan)
    winning = repr(planner["winningPlan"])
    assert INDEX in winning, winning
    assert "COLLSCAN" not in winning, winning
    assert stats["totalDocsExamined"] <= total // 10
    assert stats["totalKeysExamined"] < total
    record_testsuite_property("directory_rows", total)
    record_testsuite_property("source_documents_examined", stats["totalDocsExamined"])
    record_testsuite_property("source_index_keys_examined", stats["totalKeysExamined"])

    # The candidate predicate alone returns the three targets via the index.
    direct = call(
        http,
        explain,
        {"find": "user_search", "filter": candidate_filter(normalized)},
    )
    assert direct["executionStats"]["nReturned"] == len(targets)
    assert INDEX in repr(direct["queryPlanner"]["winningPlan"])
    assert direct["executionStats"]["totalDocsExamined"] <= total // 10

    # Full-ID lookup keeps using the primary-key index (no derived data involved).
    some = account["user"]["_id"]
    by_id = call(http, explain, {"find": "users", "filter": {"_id": some}})
    assert by_id["executionStats"]["totalDocsExamined"] <= 1

    def index_options():
        async def listing():
            return await (await db.user_search.list_indexes()).to_list(length=None)

        return call(http, listing)

    index = next(row for row in index_options() if row["name"] == INDEX)
    assert list(index["key"].items()) == [("search_grams", 1), ("_id", 1)]
    assert index.get("collation", {}).get("locale", "simple") == "simple"


def test_v4_migration_backfills_existing_accounts_and_skips_completed_work(
    api, account
):
    from app.core.migrations import apply_migrations
    from app.core.name_search import search_fields

    http, db = api
    # Model a v3 database: accounts exist but no search projection does.
    call(http, db.user_search.delete_many, {})
    call(http, db.schema_migrations.delete_one, {"_id": 4})
    before = call(http, db.users.find_one, {"_id": account["user"]["_id"]})
    call(http, apply_migrations, db)
    row = search_row(http, db, account)
    assert row == {"_id": before["_id"], **search_fields(before["name"])}
    assert call(http, db.users.find_one, {"_id": before["_id"]}) == before
    assert call(http, db.schema_migrations.count_documents, {"_id": 4}) == 1
    call(http, apply_migrations, db)
    assert search_row(http, db, account) == row
    assert call(http, db.schema_migrations.count_documents, {"_id": 4}) == 1


def test_backfill_rebuilds_legacy_users_idempotently_without_touching_users(
    api, account
):
    from app.core import name_search
    from app.core.name_search import search_fields

    http, db = api
    legacy = [
        {
            **account["user"],
            "_id": ObjectId(),
            "name": name,
            "email": f"legacy{index}@example.com",
        }
        for index, name in enumerate(["Legacy Ünal", "Old Straße", "Ålesund Test"])
    ]
    call(http, db.users.insert_many, legacy)
    # A drifted row for one legacy user and an orphan for a user that never existed.
    call(
        http,
        db.user_search.insert_many,
        [
            {"_id": legacy[0]["_id"], "search_name": "wrong", "search_grams": ["wro"]},
            {"_id": ObjectId(), **search_fields("Ghost Orphan")},
        ],
    )
    users_before = call(http, db.users.find({}).sort("_id", 1).to_list, None)

    first = call(http, name_search.rebuild_search, db)
    assert first["written"] >= len(legacy)
    assert first["removed"] == 1  # exactly the orphan
    for row in legacy:
        stored = call(http, db.user_search.find_one, {"_id": row["_id"]})
        expected = search_fields(row["name"])
        assert stored["name"] == row["name"]
        assert stored["search_name"] == expected["search_name"]
        assert set(stored["search_grams"]) == set(expected["search_grams"])
    assert found(http, account, "legacy ünal") == [str(legacy[0]["_id"])]
    assert found(http, account, "STRASSE") == [str(legacy[1]["_id"])]
    assert found(http, account, "ghost") == []

    snapshot = call(http, db.user_search.find({}).sort("_id", 1).to_list, None)
    again = call(http, name_search.rebuild_search, db)
    assert again["removed"] == 0
    assert call(http, db.user_search.find({}).sort("_id", 1).to_list, None) == snapshot
    users_after = call(http, db.users.find({}).sort("_id", 1).to_list, None)
    assert users_after == users_before
    assert not [k for row in users_after for k in row if k.startswith("search_")]
