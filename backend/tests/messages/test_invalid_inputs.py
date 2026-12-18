"""Representative invalid classes and message validation boundaries."""

import pytest
from app.schemas.message import MessageCreate, MessageUpdate
from app.services.auth import AuthError
from bson import ObjectId
from pydantic import ValidationError

from tests.support.accounts import VALIDATION_ERROR, snapshot
from tests.support.messages import list_path, message_path


@pytest.mark.unhappy_path
@pytest.mark.parametrize("schema", [MessageCreate, MessageUpdate])
@pytest.mark.parametrize(
    "text",
    ["", " \t\r\n", "\u2003\u00a0", "x" * 5001, None, 12],
    ids=["empty", "whitespace", "unicode-whitespace", "too-long", "null", "number"],
)
def test_invalid_message_text_is_rejected(schema, text):
    with pytest.raises(ValidationError):
        schema.model_validate({"message": text})


@pytest.mark.unhappy_path
@pytest.mark.parametrize(
    "field,value",
    [("userID", str(ObjectId())), ("deleted", True), ("listID", str(ObjectId()))],
)
def test_message_payload_cannot_supply_server_owned_fields(field, value):
    with pytest.raises(ValidationError):
        MessageCreate.model_validate({"message": "Hello", field: value})


@pytest.mark.unhappy_path
@pytest.mark.parametrize(
    "operation", ["create_message", "update_message", "delete_message"]
)
@pytest.mark.parametrize("target,status", [("invalid-id", 400), ("missing", 404)])
def test_invalid_or_missing_targets_never_write(
    message_service, operation, target, status
):
    service = message_service
    if target == "missing":
        target = str(ObjectId())
        service.db.messages.find_one.return_value = None
        service.access.todo_list.side_effect = AuthError(
            404, "list_not_found", "Missing."
        )
    with pytest.raises(AuthError) as error:
        service.invoke(
            operation,
            target=target,
            changes={"message": "No upsert"}
            if operation in {"create_message", "update_message"}
            else None,
        )
    assert error.value.status == status
    service.db.messages.insert_one.assert_not_awaited()
    service.db.messages.find_one_and_update.assert_not_awaited()
    service.db.messages.replace_one.assert_not_awaited()


@pytest.mark.unhappy_path
def test_reply_lookup_is_scoped_to_conversation(message_service):
    service = message_service
    reply_id = ObjectId()
    service.db.messages.find_one.return_value = None
    with pytest.raises(AuthError) as error:
        service.invoke(
            "create_message",
            target=service.list_id,
            changes={"message": "Reply", "replyTo": str(reply_id)},
        )
    assert error.value.status == 404
    service.db.messages.find_one.assert_awaited_once_with(
        {"_id": reply_id, "listID": service.list_id},
        session=service.tx,
    )
    service.db.messages.insert_one.assert_not_awaited()


@pytest.mark.e2e
@pytest.mark.unhappy_path
@pytest.mark.parametrize(
    "method,payload",
    [("POST", {"message": " \t\n"}), ("PATCH", {"message": "x" * 5001})],
)
def test_http_validation_does_not_change_database(conversation, method, payload):
    http, db, author, _, graph = conversation
    before = snapshot(http, db)
    path = (
        list_path(graph["orphan_list"])
        if method == "POST"
        else message_path(graph["deleted_message"])
    )
    response = http.request(method, path, json=payload, headers=author["headers"])
    assert response.status_code == 422, response.text
    assert response.json() == VALIDATION_ERROR
    assert snapshot(http, db) == before


@pytest.mark.unhappy_path
@pytest.mark.parametrize(
    "params,status",
    [
        ({"limit": 0}, 422),
        ({"limit": 101}, 422),
        ({"limit": "abc"}, 422),
        ({"cursor": "not-a-cursor"}, 400),
    ],
    ids=["zero-limit", "over-limit", "nonnumeric-limit", "malformed-cursor"],
)
def test_invalid_pagination_is_rejected_before_querying(
    message_http, message_service, params, status
):
    response = message_http.get(list_path(message_service.list_id), params=params)
    assert response.status_code == status, response.text
    assert "error" in response.json()
    message_service.db.messages.find.assert_not_called()


@pytest.mark.unhappy_path
@pytest.mark.parametrize(
    "method,body",
    [("POST", "{not-json"), ("PATCH", "[]"), ("POST", "null")],
    ids=["malformed-json", "nonobject-body", "null-body"],
)
def test_invalid_json_never_reaches_service(
    message_http, message_service, method, body
):
    path = (
        list_path(message_service.list_id)
        if method == "POST"
        else message_path(message_service.row["_id"])
    )
    response = message_http.request(
        method, path, content=body, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422, response.text
    assert response.json() == VALIDATION_ERROR
    message_service.access.auth.transaction.assert_not_awaited()
