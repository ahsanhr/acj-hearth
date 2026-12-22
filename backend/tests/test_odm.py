import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from app.core import odm
from app.models.documents import make_document_family
from bson import ObjectId


def _bind_for_model_validation(documents):
    for collection, model in documents.items():
        model._document_settings = SimpleNamespace(
            name=collection, pymongo_collection=MagicMock()
        )


def test_document_family_keeps_canonical_strict_user_and_message_validation():
    documents = make_document_family("unit")
    _bind_for_model_validation(documents)
    user = documents["users"](
        name="Alice",
        email="alice@example.com",
        password_hash="$argon2id$hash",
        email_verified=False,
        disabled=False,
        auth_version=0,
        auth_serial=0,
    )
    assert isinstance(user.id, (ObjectId, type(None)))
    assert user.model_dump(by_alias=True, exclude_unset=True)["email"] == (
        "alice@example.com"
    )
    with pytest.raises(ValueError):
        documents["users"](
            name=" Alice ",
            email="alice@example.com",
            password_hash="$argon2id$hash",
            email_verified=False,
            disabled=False,
            auth_version=0,
            auth_serial=0,
        )
    with pytest.raises(ValueError):
        documents["messages"](
            listID=ObjectId(), userID=None, message="not a tombstone", deleted=False
        )
    tombstone = documents["messages"](
        listID=ObjectId(), userID=None, message="message deleted", deleted=True
    )
    assert tombstone.userID is None


def test_document_export_preserves_omitted_fields_and_hides_beanie_fields():
    documents = make_document_family("export")
    _bind_for_model_validation(documents)
    task = documents["tasks"](listID=ObjectId(), title="One")
    exported = task.model_dump(by_alias=True, exclude_unset=True)
    assert exported == {"listID": task.listID, "title": "One"}
    assert "id" not in exported
    assert "_class_id" not in exported
    assert "revision_id" not in exported


def test_helpers_fail_closed_until_database_binding_is_initialized():
    database = MagicMock()
    database.name = "unbound"
    database.client = object()

    with pytest.raises(RuntimeError, match="not initialized"):
        asyncio.run(odm.find_one(database, "users", {}))
    with pytest.raises(RuntimeError, match="not initialized"):
        asyncio.run(odm.insert_one(database, "users", {}))


def test_service_helpers_delegate_to_initialized_beanie_models(monkeypatch):
    database = MagicMock()
    database.name = "helper_db"
    database.client = object()
    inserted_id = ObjectId()
    stored = {"_id": inserted_id, "name": "Alice"}
    document = SimpleNamespace(
        id=inserted_id,
        insert=AsyncMock(),
        model_dump=Mock(return_value=stored),
    )
    query = Mock()
    query.sort.return_value = query
    query.limit.return_value = query
    query.to_list = AsyncMock(return_value=[document])
    model = SimpleNamespace(
        model_validate=Mock(return_value=document),
        find_one=AsyncMock(return_value=document),
        find=Mock(return_value=query),
    )
    monkeypatch.setitem(
        odm._registry,
        odm._key(database),
        SimpleNamespace(documents={"users": model}),
    )

    async def run():
        session = object()
        result = await odm.insert_one(
            database, "users", {"name": "Alice"}, session=session
        )
        assert result.inserted_id == inserted_id
        document.insert.assert_awaited_once_with(session=session)
        assert (
            await odm.find_one(
                database, "users", {"email": "alice@example.com"}, session=session
            )
            == stored
        )
        assert await odm.find_many(
            database,
            "users",
            {},
            sort=[("name", 1)],
            limit=4,
            session=session,
        ) == [stored]
        model.find_one.assert_awaited_once_with(
            {"email": "alice@example.com"}, session=session
        )
        model.find.assert_called_once_with({}, session=session)
        query.sort.assert_called_once_with([("name", 1)])
        query.limit.assert_called_once_with(4)

    asyncio.run(run())


def test_initialize_odm_uses_skip_indexes_majority_and_release(monkeypatch):
    class Collection:
        def __init__(self):
            self.write_concern = None

        def with_options(self, *, write_concern):
            self.write_concern = write_concern
            return self

    class Database:
        name = "unit_db"
        client = object()

        def __init__(self):
            self.collections = {}

        def __getitem__(self, name):
            return self.collections.setdefault(name, Collection())

    database = Database()
    init = AsyncMock()

    async def initialize(*, database, document_models, skip_indexes):
        assert skip_indexes is True
        for model in document_models:
            model._document_settings = SimpleNamespace(
                name=model.Settings.name,
                pymongo_collection=database[model.Settings.name],
            )

    init.side_effect = initialize
    monkeypatch.setattr(odm, "init_beanie", init)

    asyncio.run(odm.initialize_odm(database))
    init.assert_awaited_once()
    assert init.await_args.kwargs["skip_indexes"] is True
    bound_models = init.await_args.kwargs["document_models"]
    assert len(bound_models) == 13
    assert "user_search" in {model.Settings.name for model in bound_models}
    assert all("_class_id" not in model.model_fields for model in bound_models)
    binding = odm._registry[odm._key(database)]
    assert all(
        model.get_pymongo_collection().write_concern.document == {"w": "majority"}
        for model in binding.documents.values()
    )

    odm.release_odm(database)
    with pytest.raises(RuntimeError, match="not initialized"):
        asyncio.run(odm.find_one(database, "users", {}))


def test_social_models_reject_self_relationships_and_unordered_pairs():
    from datetime import UTC, datetime, timedelta

    documents = make_document_family("social_validation")
    _bind_for_model_validation(documents)
    left, right = sorted((ObjectId(), ObjectId()))
    now = datetime.now(UTC)
    fields = {
        "leftID": left,
        "rightID": right,
        "requestedBy": left,
        "status": "pending",
        "createdAt": now,
        "updatedAt": now,
        "expiresAt": now + timedelta(days=1),
    }
    assert documents["friendships"](**fields).leftID == left
    with pytest.raises(ValueError):
        documents["friendships"](**{**fields, "leftID": right, "rightID": left})
    with pytest.raises(ValueError):
        documents["friendships"](**{**fields, "expiresAt": None})
    with pytest.raises(ValueError):
        documents["direct_board_invitations"](
            boardID=ObjectId(),
            senderID=left,
            recipientID=left,
            status="pending",
            createdAt=now,
            updatedAt=now,
            expiresAt=now + timedelta(days=1),
        )


def test_user_search_record_is_typed_and_separate_from_the_user_model():
    from app.core.name_search import search_fields

    documents = make_document_family("search_validation")
    _bind_for_model_validation(documents)
    fields = search_fields("Straße Ünal")
    record = documents["user_search"](**fields)
    exported = record.model_dump(by_alias=True, exclude_unset=True)
    assert exported["search_name"] == fields["search_name"]
    assert list(exported["search_grams"]) == list(fields["search_grams"])
    assert "id" not in exported and "_class_id" not in exported
    # Derived search data never becomes a canonical user field.
    assert not [name for name in documents["users"].model_fields if "search" in name]
    with pytest.raises(ValueError):
        documents["user_search"](search_name="straße")  # grams are required
    with pytest.raises(ValueError):
        documents["user_search"](search_name="abc", search_grams="abc")
    with pytest.raises(ValueError):
        documents["user_search"](**fields, email="private@example.com")


def test_block_model_rejects_self_blocking():
    from datetime import UTC, datetime

    documents = make_document_family("block_validation")
    _bind_for_model_validation(documents)
    uid = ObjectId()
    with pytest.raises(ValueError):
        documents["user_blocks"](
            blockerID=uid, blockedID=uid, createdAt=datetime.now(UTC)
        )
