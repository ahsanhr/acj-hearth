"""Mocked authorization boundaries plus representative live-identity checks."""

import pytest
from app.services.auth import AuthError
from bson import ObjectId

from tests.support.accounts import create_account, snapshot
from tests.support.messages import list_path, message_path

pytestmark = pytest.mark.unhappy_path


@pytest.mark.parametrize("operation", ["update_message", "delete_message"])
def test_only_author_can_modify_active_message(message_service, operation):
    service = message_service
    service.db.messages.find_one.return_value = {**service.row, "userID": ObjectId()}
    with pytest.raises(AuthError) as error:
        service.invoke(
            operation,
            changes={"message": "Forbidden"} if operation == "update_message" else None,
        )
    assert error.value.status == 403
    service.db.messages.find_one_and_update.assert_not_awaited()
    service.db.messages.replace_one.assert_not_awaited()
    service.db.messages.delete_one.assert_not_awaited()


@pytest.mark.parametrize(
    "operation",
    ["create_message", "update_message", "delete_message", "get_list_messages"],
)
def test_service_stops_when_list_access_is_denied(message_service, operation):
    service = message_service
    service.access.todo_list.side_effect = AuthError(403, "forbidden", "Not a member.")
    with pytest.raises(AuthError) as error:
        service.invoke(
            operation,
            target=service.list_id
            if operation in {"create_message", "get_list_messages"}
            else None,
            changes={"message": "Forbidden"}
            if operation in {"create_message", "update_message"}
            else None,
        )
    assert error.value.status == 403
    service.db.messages.insert_one.assert_not_awaited()
    service.db.messages.find_one_and_update.assert_not_awaited()
    service.db.messages.replace_one.assert_not_awaited()


@pytest.mark.e2e
@pytest.mark.parametrize(
    "method,actor",
    [("GET", "anonymous"), ("POST", "outsider"), ("DELETE", "board-owner")],
)
def test_http_requires_live_identity_membership_and_authorship(
    conversation, method, actor
):
    http, db, _, board_owner, graph = conversation
    if actor == "anonymous":
        headers, status = {}, 401
    elif actor == "outsider":
        headers = create_account(http, db, "outsider@example.com")["headers"]
        status = 403
    else:
        headers, status = board_owner["headers"], 403
    before = snapshot(http, db)
    path = (
        message_path(graph["deleted_message"])
        if method == "DELETE"
        else list_path(graph["orphan_list"])
    )
    response = http.request(
        method,
        path,
        headers=headers,
        **({"json": {"message": "Forbidden"}} if method == "POST" else {}),
    )
    assert response.status_code == status, response.text
    assert snapshot(http, db) == before
