"""Message sanitization, reply preservation and transactional integrity."""

import pytest
from app.models.message import tombstone_document
from app.services.auth import AuthError
from app.services.message import public_message
from bson import ObjectId
from pymongo.errors import OperationFailure

from tests.support.accounts import (
    assert_one_transaction,
    intercept_writes,
    snapshot,
    transaction_writes,
)
from tests.support.auth import call, token_session
from tests.support.messages import list_path, message_path


@pytest.mark.regression
def test_tombstone_whitelists_metadata_without_mutating_original():
    original = {
        "_id": ObjectId(),
        "listID": ObjectId(),
        "userID": ObjectId(),
        "createdAt": token_session()["expires_at"],
        "replyTo": ObjectId(),
        "message": "private text",
        "author": "cached author",
        "attachments": [{"url": "private attachment"}],
        "unknown_cached_content": "secret",
    }
    result = tombstone_document(original)
    assert result == {
        **{key: original[key] for key in ("_id", "listID", "createdAt", "replyTo")},
        "userID": None,
        "message": "message deleted",
        "deleted": True,
    }
    assert original["message"] == "private text"
    assert "attachments" in original
    assert tombstone_document(result) == result


@pytest.mark.e2e
@pytest.mark.regression
def test_delete_removes_private_content_preserves_replies_and_cannot_restore(
    conversation, monkeypatch
):
    http, db, author, member, graph = conversation
    mid = graph["deleted_message"]  # Despite the legacy fixture name, initially active.
    call(
        http,
        db.messages.update_one,
        {"_id": mid},
        {
            "$set": {
                "author": "cached secret",
                "attachments": ["private URL"],
                "extra": "secret",
            }
        },
    )
    original = call(http, db.messages.find_one, {"_id": mid})
    reply = call(http, db.messages.find_one, {"_id": graph["reply"]})
    writes = transaction_writes(monkeypatch, db.name)
    response = http.delete(message_path(mid), headers=author["headers"])
    assert response.status_code == 200, response.text
    assert_one_transaction(writes, {"users", "boards", "messages"})
    expected = {
        **{
            key: original[key]
            for key in ("_id", "listID", "createdAt", "replyTo")
            if key in original
        },
        "userID": None,
        "message": "message deleted",
        "deleted": True,
    }
    assert call(http, db.messages.find_one, {"_id": mid}) == expected
    assert call(http, db.messages.find_one, {"_id": graph["reply"]}) == reply
    public = response.json()
    assert public["id"] == str(mid)
    assert public["userID"] is None
    assert public["author"] == "DELETED-USER"
    assert public["message"] == "message deleted"
    assert public["deleted"] is True
    listing = http.get(list_path(graph["orphan_list"]), headers=member["headers"])
    assert listing.status_code == 200, listing.text
    assert public in listing.json()["items"]
    before = snapshot(http, db)
    for method, kwargs in [("PATCH", {"json": {"message": "restore"}}), ("DELETE", {})]:
        denied = http.request(
            method, message_path(mid), headers=author["headers"], **kwargs
        )
        assert denied.status_code == 409, denied.text
        assert denied.json()["error"]["code"] == "message_deleted"
    assert snapshot(http, db) == before
    response = http.post(
        list_path(graph["orphan_list"]),
        json={"message": "Reply to placeholder", "replyTo": str(mid)},
        headers=member["headers"],
    )
    assert response.status_code == 201, response.text
    assert response.json()["replyTo"] == str(mid)


@pytest.mark.regression
@pytest.mark.parametrize("operation", ["update_message", "delete_message"])
def test_deleted_messages_cannot_be_modified(message_service, operation):
    service = message_service
    service.db.messages.find_one.return_value = {
        **service.row,
        "userID": None,
        "message": "message deleted",
        "deleted": True,
    }
    with pytest.raises(AuthError) as error:
        service.invoke(
            operation,
            changes={"message": "Restore"} if operation == "update_message" else None,
        )
    assert error.value.status == 409
    assert error.value.code == "message_deleted"
    service.db.messages.find_one_and_update.assert_not_awaited()
    service.db.messages.replace_one.assert_not_awaited()


@pytest.mark.regression
@pytest.mark.parametrize("deleted,author", [(True, "Cached name"), (False, None)])
def test_public_message_never_leaks_deleted_or_missing_authors_content(
    message_service, deleted, author
):
    result = public_message({**message_service.row, "deleted": deleted}, author)
    assert result["userID"] is None
    assert result["author"] == "DELETED-USER"
    assert result["message"] == "message deleted"
    assert result["deleted"] is True


@pytest.mark.e2e
@pytest.mark.regression
def test_cursor_pagination_is_stable_across_ties_and_tombstones(conversation):
    http, db, author, _, graph = conversation
    path = list_path(graph["other_list"])
    # Insert out of order, all at the same timestamp: _id must break ties.
    ids = [ObjectId() for _ in range(5)]
    created = graph["documents"]["messages"][0]["createdAt"]
    rows = [
        {
            "_id": mid,
            "listID": graph["other_list"],
            "userID": author["user"]["_id"],
            "message": str(index),
            "createdAt": created,
            "deleted": False,
        }
        for index, mid in enumerate(ids)
    ]
    call(http, db.messages.insert_many, list(reversed(rows)))
    before = snapshot(http, db)
    first = http.get(path, params={"limit": 2}, headers=author["headers"])
    assert first.status_code == 200, first.text
    assert snapshot(http, db) == before  # Listing must not touch mutation counters.
    page = first.json()
    assert [row["id"] for row in page["items"]] == list(map(str, ids[:2]))
    cursor = page["nextCursor"]
    assert isinstance(cursor, str) and cursor
    # Delete the anchor using the real API; its cursor must remain usable.
    deleted = http.delete(message_path(ids[1]), headers=author["headers"])
    assert deleted.status_code == 200, deleted.text
    seen = [row["id"] for row in page["items"]]
    for _ in range(3):
        response = http.get(
            path, params={"limit": 2, "cursor": cursor}, headers=author["headers"]
        )
        assert response.status_code == 200, response.text
        page = response.json()
        assert len(page["items"]) <= 2
        seen.extend(row["id"] for row in page["items"])
        cursor = page["nextCursor"]
        if cursor is None:
            break
    assert cursor is None
    assert seen == list(map(str, ids))
    assert len(seen) == len(set(seen))
    # A valid cursor cannot be reused to read a different list.
    invalid = http.get(
        list_path(graph["orphan_list"]),
        params={"cursor": first.json()["nextCursor"]},
        headers=author["headers"],
    )
    assert invalid.status_code == 400, invalid.text


@pytest.mark.e2e
@pytest.mark.regression
def test_failed_deletion_rolls_back_tombstone_and_coordination_writes(
    conversation, monkeypatch
):
    http, db, author, _, graph = conversation
    before = snapshot(http, db)
    reached = []

    async def fail_after_message_write(collection, method, args, kwargs):
        if collection == "messages":
            reached.append(method)
            assert kwargs.get("session") is not None
            raise OperationFailure(
                "Injected failure after a real message write", code=2
            )

    intercept_writes(monkeypatch, db.name, fail_after_message_write)
    response = http.delete(
        message_path(graph["deleted_message"]), headers=author["headers"]
    )
    assert response.status_code == 503, response.text
    assert reached, "Failure injection must reach the real message write"
    assert snapshot(http, db) == before
