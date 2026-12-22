import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from app.api.deps import current_identity
from app.core.security import utcnow
from app.main import create_app
from app.schemas.social import SocialPreferences
from app.services import social
from app.services.auth import AuthError
from bson import ObjectId
from fastapi.testclient import TestClient
from pydantic import ValidationError


@pytest.mark.parametrize(
    "values",
    [
        {"discoverable": 0},
        {"allow_friend_requests": "false"},
        {"board_invites": "strangers"},
        {"user_id": str(ObjectId())},
    ],
)
def test_social_preferences_reject_invalid_fields(values):
    with pytest.raises(ValidationError):
        SocialPreferences.model_validate(values)


def test_friend_pair_is_canonical_and_decline_cooldown_has_retry_after():
    first, second = ObjectId(), ObjectId()
    assert social.pair(first, second) == social.pair(second, first)
    with pytest.raises(AuthError) as error:
        social._cooldown({"status": "declined", "updatedAt": utcnow()})
    assert error.value.status == 429 and error.value.retry_after > 0
    social._cooldown({"status": "declined", "updatedAt": utcnow() - timedelta(days=2)})


def test_friend_request_is_idempotent_and_forwards_transaction(monkeypatch):
    actor, target, rid = ObjectId(), ObjectId(), ObjectId()
    tx = object()
    access = SimpleNamespace(actor=AsyncMock(return_value=actor))

    async def transaction(callback):
        return await callback(tx)

    access.auth = SimpleNamespace(transaction=transaction)
    monkeypatch.setattr(social, "ResourceAccess", lambda _db: access)
    query = AsyncMock(
        side_effect=[
            None,
            None,
            {
                "_id": rid,
                "status": "pending",
                "requestedBy": actor,
                "expiresAt": utcnow() + timedelta(days=1),
            },
        ]
    )
    insert = AsyncMock()
    monkeypatch.setattr(social.odm, "find_one", query)
    monkeypatch.setattr(social.odm, "insert_one", insert)
    identity = ({"_id": actor}, {"session_id": "session"})
    result = asyncio.run(social.send_friend_request(object(), identity, target))
    assert result == {"id": str(rid), "status": "pending"}
    access.actor.assert_awaited_once_with(identity, tx, referenced_users=(target,))
    assert all(call.kwargs["session"] is tx for call in query.await_args_list)
    insert.assert_not_awaited()


def test_disabled_friend_requests_do_not_insert_relationship(monkeypatch):
    actor, target = ObjectId(), ObjectId()
    access = SimpleNamespace(actor=AsyncMock(return_value=actor))

    async def transaction(callback):
        return await callback(object())

    access.auth = SimpleNamespace(transaction=transaction)
    monkeypatch.setattr(social, "ResourceAccess", lambda _db: access)
    monkeypatch.setattr(
        social.odm,
        "find_one",
        AsyncMock(side_effect=[None, {"allow_friend_requests": False}]),
    )
    insert = AsyncMock()
    monkeypatch.setattr(social.odm, "insert_one", insert)
    with pytest.raises(AuthError) as error:
        asyncio.run(social.send_friend_request(object(), ({"_id": actor}, {}), target))
    assert error.value.code == "requests_disabled"
    insert.assert_not_awaited()


def test_authenticated_search_is_rate_limited_without_database(
    auth_settings, monkeypatch
):
    database = MagicMock()
    from app.core.abuse import AttemptLimiter

    # Explicitly inject the synchronous in-process limiter (adapted by the app's
    # resolve helper); the default SharedAttemptLimiter needs a real database.
    app = create_app(
        auth_settings,
        database,
        initialize_database=False,
        abuse_limiter=AttemptLimiter(),
    )
    app.dependency_overrides[current_identity] = lambda: (
        {"_id": ObjectId("111111111111111111111111")},
        {},
    )
    search = AsyncMock(return_value={"items": [], "nextCursor": None})
    monkeypatch.setattr(social, "search_people", search)
    with TestClient(app) as client:
        for _ in range(60):
            assert client.get("/api/v1/users/search?q=Name").status_code == 200
        result = client.get("/api/v1/users/search?q=Name")
    assert result.status_code == 429 and int(result.headers["retry-after"]) > 0
    assert search.await_count == 60


def test_read_receipts_are_version_scoped_and_never_write_board_membership(monkeypatch):
    from datetime import UTC, datetime

    from app.schemas.social import SeenNotifications
    from app.services import notifications

    actor, friend_id, invitation_id = ObjectId(), ObjectId(), ObjectId()
    stamp = datetime.now(UTC)
    tx = object()
    access = SimpleNamespace(actor=AsyncMock(return_value=actor))

    async def transaction(callback):
        return await callback(tx)

    access.auth = SimpleNamespace(transaction=transaction)
    monkeypatch.setattr(notifications, "ResourceAccess", lambda _db: access)
    collections = {
        name: SimpleNamespace(
            update_many=AsyncMock(return_value=SimpleNamespace(modified_count=1))
        )
        for name in ("friendships", "direct_board_invitations")
    }
    database = MagicMock()
    database.__getitem__.side_effect = collections.__getitem__
    payload = SeenNotifications(
        friend_requests=[{"id": friend_id, "createdAt": stamp}],
        board_invitations=[{"id": invitation_id, "createdAt": stamp}],
    )
    identity = ({"_id": actor}, {})
    result = asyncio.run(notifications.mark_read(database, identity, payload))
    assert result == {"marked": 2}
    access.actor.assert_awaited_once_with(identity, tx, write=False)
    for name, item_id in [
        ("friendships", friend_id),
        ("direct_board_invitations", invitation_id),
    ]:
        query = collections[name].update_many.await_args.args[0]
        assert {"$or": [{"_id": item_id, "createdAt": stamp}]} in query["$and"]
        assert query["status"] == "pending" and query["readAt"] is None
        assert collections[name].update_many.await_args.kwargs["session"] is tx
    assert {call.args[0] for call in database.__getitem__.call_args_list} == set(
        collections
    )


def test_read_receipts_reject_naive_timestamps_and_unbounded_batches():
    from datetime import UTC, datetime

    from app.schemas.social import SeenNotifications

    uid = ObjectId()
    with pytest.raises(ValidationError):
        SeenNotifications(
            friend_requests=[{"id": uid, "createdAt": "2026-12-20T00:00:00"}]
        )
    with pytest.raises(ValidationError):
        SeenNotifications(
            board_invitations=[{"id": uid, "createdAt": datetime.now(UTC)}] * 101
        )
