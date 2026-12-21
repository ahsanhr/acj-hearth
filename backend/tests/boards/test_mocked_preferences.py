import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.services import board
from app.services.auth import AuthError
from app.services.resources import require_board_additions
from bson import ObjectId


def test_direct_addition_guard_always_requires_consent():
    owner, existing, newcomer = ObjectId(), ObjectId(), ObjectId()
    tx = object()
    database = object()
    asyncio.run(
        require_board_additions(database, owner, [owner, existing], [existing], tx=tx)
    )
    with pytest.raises(AuthError) as error:
        asyncio.run(
            require_board_additions(
                database, owner, [owner, existing, newcomer], [existing], tx=tx
            )
        )
    assert error.value.code == "invitation_required"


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
