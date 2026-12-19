"""Successful message operations: unit contracts and real-DB API flows."""

from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from app.core import odm
from app.main import create_app
from app.schemas.message import MessageCreate, MessageUpdate
from bson import ObjectId
from pymongo import ReturnDocument

from tests.support.accounts import assert_one_transaction, transaction_writes
from tests.support.auth import call
from tests.support.messages import list_path, message_path


@pytest.mark.happy_path
def test_message_routes_are_registered(auth_settings):
    schema = create_app(auth_settings, initialize_database=False).openapi()
    for path, methods in {
        "/api/v1/lists/{list_id}/messages/": {"get", "post"},
        "/api/v1/messages/{message_id}": {"patch", "delete"},
    }.items():
        assert methods <= set(schema["paths"].get(path, {})), path


@pytest.mark.happy_path
@pytest.mark.parametrize("schema", [MessageCreate, MessageUpdate])
@pytest.mark.parametrize(
    "text",
    ["x", "x" * 5000, "  Hello 🌍\n  "],
    ids=["minimum", "maximum", "unicode-and-whitespace"],
)
def test_message_text_boundaries_preserve_content(schema, text):
    assert schema.model_validate({"message": text}).message == text


@pytest.mark.happy_path
def test_create_uses_authorized_actor_and_transaction(message_service):
    service = message_service
    result = service.invoke(
        "create_message", target=service.list_id, changes={"message": "Hello"}
    )
    service.access.actor.assert_awaited_once_with(service.identity, service.tx)
    service.access.todo_list.assert_awaited_once_with(
        service.list_id, service.actor, service.tx
    )
    service.access.auth.transaction.assert_awaited_once()
    insert_call = odm.insert_one.await_args
    assert insert_call.args[:2] == (service.db, "messages")
    stored = insert_call.args[2]
    assert stored["userID"] == service.actor
    assert stored["listID"] == service.list_id
    assert stored["message"] == "Hello"
    assert stored["deleted"] is False
    assert insert_call.kwargs == {"session": service.tx}
    assert result["id"] == str(stored["_id"])
    assert result["author"] == "Alice"


@pytest.mark.happy_path
def test_edit_only_updates_text_in_transaction(message_service):
    service = message_service
    service.db.messages.find_one_and_update.return_value = {
        **service.row,
        "message": "Edited",
    }
    result = service.invoke("update_message", changes={"message": "Edited"})
    service.db.messages.find_one_and_update.assert_awaited_once_with(
        {"_id": service.row["_id"], "userID": service.actor, "deleted": {"$ne": True}},
        {"$set": {"message": "Edited"}},
        return_document=ReturnDocument.AFTER,
        session=service.tx,
    )
    assert result["message"] == "Edited"
    assert result["createdAt"] == service.row["createdAt"]


@pytest.mark.e2e
@pytest.mark.happy_path
def test_create_reply_and_edit_message(conversation, monkeypatch):
    http, db, author, member, graph = conversation
    path = list_path(graph["orphan_list"])
    writes = transaction_writes(monkeypatch, db.name)
    response = http.post(
        path,
        json={"message": "  Hello 🌍\n", "replyTo": str(graph["reply"])},
        headers=author["headers"],
    )
    assert response.status_code == 201, response.text
    assert_one_transaction(writes, {"users", "boards", "messages"})
    message = response.json()
    assert set(message) == {
        "id",
        "listID",
        "userID",
        "author",
        "message",
        "createdAt",
        "deleted",
        "replyTo",
    }
    assert message["message"] == "  Hello 🌍\n"
    assert message["listID"] == str(graph["orphan_list"])
    assert message["userID"] == str(author["user"]["_id"])
    assert message["author"] == author["user"]["name"]
    assert message["replyTo"] == str(graph["reply"])
    assert message["deleted"] is False
    mid = ObjectId(message["id"])
    before = call(http, db.messages.find_one, {"_id": mid})
    assert before["replyTo"] == graph["reply"]
    assert before["listID"] == graph["orphan_list"]
    response = http.patch(
        message_path(mid), json={"message": "Edited"}, headers=author["headers"]
    )
    assert response.status_code == 200, response.text
    assert response.json() == {**message, "message": "Edited"}
    assert call(http, db.messages.find_one, {"_id": mid}) == {
        **before,
        "message": "Edited",
    }
    listing = http.get(path, headers=member["headers"])
    assert listing.status_code == 200, listing.text
    assert response.json() in listing.json()["items"]


@pytest.mark.e2e
@pytest.mark.happy_path
def test_empty_conversation_returns_empty_page(conversation):
    http, _, author, _, graph = conversation
    response = http.get(list_path(graph["other_list"]), headers=author["headers"])
    assert response.status_code == 200, response.text
    assert response.json() == {"items": [], "nextCursor": None}


@pytest.mark.happy_path
def test_paginated_read_is_bounded_and_uses_read_only_access(message_service):
    service = message_service
    rows = [{**service.row, "_id": ObjectId()} for _ in range(3)]
    cursor = Mock()
    cursor.sort.return_value = cursor
    cursor.limit.return_value = cursor
    cursor.to_list = AsyncMock(return_value=rows)
    service.db.messages.find = Mock(return_value=cursor)
    authors = MagicMock()
    authors.__aiter__.return_value = [{"_id": service.actor, "name": "Alice"}]
    service.db.users.find = Mock(return_value=authors)
    page = service.invoke("get_list_messages", target=service.list_id, limit=2)
    assert [row["id"] for row in page["items"]] == [str(row["_id"]) for row in rows[:2]]
    assert page["nextCursor"]
    service.access.actor.assert_awaited_once_with(service.identity, write=False)
    service.access.todo_list.assert_awaited_once_with(
        service.list_id, service.actor, write=False
    )
    service.access.auth.transaction.assert_not_awaited()
    # Accept either PyMongo's cursor limit or a bounded to_list, not an
    # unbounded fetch followed by slicing the entire conversation in Python.
    query = odm.find_many.await_args
    assert query.args[:2] == (service.db, "messages")
    assert query.kwargs["sort"] == [("createdAt", 1), ("_id", 1)]
    assert query.kwargs["limit"] == 3
    assert query.kwargs.get("session") is None


@pytest.mark.happy_path
def test_delete_replaces_content_with_anonymous_tombstone(message_service):
    service = message_service
    original = {**service.row, "attachments": ["secret"], "author": "cached name"}
    service.db.messages.find_one.return_value = original
    service.db.messages.replace_one.return_value.matched_count = 1
    result = service.invoke("delete_message")
    service.access.actor.assert_awaited_once_with(service.identity, service.tx)
    service.access.todo_list.assert_awaited_once_with(
        service.list_id, service.actor, service.tx
    )
    service.access.auth.transaction.assert_awaited_once()
    service.db.messages.replace_one.assert_awaited_once()
    args = service.db.messages.replace_one.await_args
    assert args.kwargs["session"] is service.tx
    assert args.args[0]["_id"] == service.row["_id"]
    assert args.args[1] == {
        "_id": service.row["_id"],
        "listID": service.list_id,
        "createdAt": service.row["createdAt"],
        "replyTo": None,
        "userID": None,
        "message": "message deleted",
        "deleted": True,
    }
    service.db.messages.delete_one.assert_not_awaited()
    assert result["deleted"] is True
    assert result["userID"] is None
    assert result["message"] == "message deleted"


@pytest.mark.e2e
@pytest.mark.happy_path
def test_default_and_maximum_page_sizes(conversation):
    http, db, author, _, graph = conversation
    path = list_path(graph["other_list"])
    created = graph["documents"]["messages"][0]["createdAt"]
    rows = [
        {
            "_id": ObjectId(),
            "listID": graph["other_list"],
            "userID": author["user"]["_id"],
            "message": str(index),
            "createdAt": created,
        }
        for index in range(101)
    ]
    call(http, db.messages.insert_many, rows)
    for params, count in [({}, 50), ({"limit": 100}, 100)]:
        response = http.get(path, params=params, headers=author["headers"])
        assert response.status_code == 200, response.text
        assert len(response.json()["items"]) == count
        assert response.json()["nextCursor"]
