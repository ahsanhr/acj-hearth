import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from app.schemas.preferences import AccountPreferences
from app.services import board
from app.services.auth import AuthError
from app.services.resources import require_board_additions
from app.services.user import AccountService
from bson import ObjectId


def test_direct_addition_guard_requires_explicit_opt_in_and_forwards_session(
    monkeypatch,
):
    owner, existing, newcomer = ObjectId(), ObjectId(), ObjectId()
    tx = object()
    database = object()
    allowed = AsyncMock(return_value=[{"_id": newcomer}])
    monkeypatch.setattr("app.services.resources.odm.find_many", allowed)
    asyncio.run(
        require_board_additions(database, owner, [owner, existing], [existing], tx=tx)
    )
    allowed.assert_not_awaited()
    asyncio.run(
        require_board_additions(
            database, owner, [owner, existing, newcomer], [existing], tx=tx
        )
    )
    allowed.assert_awaited_once_with(
        database,
        "user_preferences",
        {"_id": {"$in": [newcomer]}, "allow_board_adds": True},
        limit=1,
        session=tx,
    )
    allowed.return_value = []
    with pytest.raises(AuthError) as error:
        asyncio.run(require_board_additions(database, owner, [newcomer], tx=tx))
    assert error.value.code == "board_addition_blocked"


def test_board_privacy_and_link_revocation_use_one_owner_transaction(monkeypatch):
    owner, bid = ObjectId(), ObjectId()
    tx = object()
    database = SimpleNamespace(
        boards=SimpleNamespace(update_one=AsyncMock()),
        board_preferences=SimpleNamespace(update_one=AsyncMock()),
        board_invitations=SimpleNamespace(update_many=AsyncMock()),
    )

    async def transaction(callback):
        return await callback(tx)

    access = SimpleNamespace(
        actor=AsyncMock(return_value=owner),
        board=AsyncMock(
            return_value={"_id": bid, "createdBy": owner, "boardName": "Old"}
        ),
        auth=SimpleNamespace(transaction=transaction),
    )
    monkeypatch.setattr(board, "ResourceAccess", lambda _database: access)
    updated = asyncio.run(
        board.update_board(
            str(bid),
            {"allowInviteLinks": False, "boardName": "New"},
            identity=object(),
            database=database,
        )
    )
    assert updated["boardName"] == "New" and updated["allowInviteLinks"] is False
    database.board_preferences.update_one.assert_awaited_once_with(
        {"_id": bid}, {"$set": {"allowInviteLinks": False}}, upsert=True, session=tx
    )
    database.board_invitations.update_many.assert_awaited_once_with(
        {"boardID": bid, "revoked": False}, {"$set": {"revoked": True}}, session=tx
    )
    database.boards.update_one.assert_awaited_once_with(
        {"_id": bid}, {"$set": {"boardName": "New"}}, session=tx
    )
    access.actor.return_value = ObjectId()
    with pytest.raises(AuthError) as error:
        asyncio.run(
            board.update_board(
                str(bid),
                {"allowInviteLinks": True},
                identity=object(),
                database=database,
            )
        )
    assert error.value.status == 403
    assert database.board_preferences.update_one.await_count == 1


def test_account_preference_update_is_scoped_to_confirmed_identity():
    uid = ObjectId()
    tx = object()
    database = SimpleNamespace(
        users=Mock(), user_preferences=SimpleNamespace(update_one=AsyncMock())
    )

    async def transaction(callback):
        return await callback(tx)

    auth = SimpleNamespace(confirmed_user=AsyncMock(), transaction=transaction)
    service = AccountService(database, auth)
    user = {"_id": uid}
    result = asyncio.run(
        service.update_preferences(
            user, "current-session", AccountPreferences(allow_board_adds=False)
        )
    )
    assert result == {"allow_board_adds": False}
    auth.confirmed_user.assert_awaited_once_with(user, "current-session", tx)
    database.user_preferences.update_one.assert_awaited_once_with(
        {"_id": uid}, {"$set": {"allow_board_adds": False}}, upsert=True, session=tx
    )
