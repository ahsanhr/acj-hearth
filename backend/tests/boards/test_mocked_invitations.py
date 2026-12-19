import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.core import odm
from app.services import board_invitation as invitations
from app.services.auth import AuthError
from bson import ObjectId


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *_args):
        return self

    async def to_list(self, length):
        return self.rows[:length]


class Collection:
    def __init__(self, rows=()):
        self.rows = list(rows)
        self.update = None

    def find(self, *_args, **_kwargs):
        return Cursor(self.rows)

    async def update_one(self, query, update, **_kwargs):
        self.update = (query, update)
        return SimpleNamespace(matched_count=1)


class Access:
    def __init__(self, database, actor_id, owner_id):
        self.db = database
        self.actor_id = actor_id
        self.owner_id = owner_id
        self.auth = SimpleNamespace(transaction=self.transaction)

    async def transaction(self, callback):
        return await callback(object())

    async def actor(self, _identity, _tx=None, **_kwargs):
        return self.actor_id

    async def board(self, _board_id, _actor, _tx=None, **_kwargs):
        return {"createdBy": self.owner_id}


@pytest.mark.happy_path
@pytest.mark.parametrize("action", ["list", "revoke"])
def test_owner_can_manage_invitation_metadata_without_exposing_token(
    monkeypatch, action
):
    now = datetime.now(UTC)
    row = {
        "_id": ObjectId(),
        "boardID": ObjectId(),
        "token_hash": "secret-hash",
        "createdBy": ObjectId(),
        "createdAt": now,
        "expiresAt": now + timedelta(days=3),
        "revoked": False,
    }
    board_id = row["boardID"]
    collection = Collection([row])
    database = SimpleNamespace(board_invitations=collection)
    access = Access(database, row["createdBy"], row["createdBy"])
    monkeypatch.setattr(invitations, "ResourceAccess", lambda _db: access)

    async def find_many(_database, _name, _filter, **_kwargs):
        return collection.rows

    monkeypatch.setattr(odm, "find_many", find_many)

    if action == "list":
        result = asyncio.run(
            invitations.list_board_invitations(
                str(board_id), identity=(None, object()), database=database
            )
        )
        assert result[0]["id"] == str(row["_id"])
        assert "token" not in result[0] and "token_hash" not in result[0]
    else:
        result = asyncio.run(
            invitations.revoke_board_invitation(
                str(board_id),
                str(row["_id"]),
                identity=(None, object()),
                database=database,
            )
        )
        assert result == {"id": str(row["_id"]), "revoked": True}
        assert collection.update[1] == {"$set": {"revoked": True}}


@pytest.mark.unhappy_path
def test_non_owner_cannot_list_or_revoke_invitations(monkeypatch):
    board_id = ObjectId()
    invitation_id = ObjectId()
    database = SimpleNamespace(board_invitations=Collection())
    access = Access(database, ObjectId(), ObjectId())
    monkeypatch.setattr(invitations, "ResourceAccess", lambda _db: access)

    with pytest.raises(AuthError) as error:
        asyncio.run(
            invitations.list_board_invitations(
                str(board_id), identity=(None, object()), database=database
            )
        )
    assert error.value.status == 403
    with pytest.raises(AuthError) as error:
        asyncio.run(
            invitations.revoke_board_invitation(
                str(board_id),
                str(invitation_id),
                identity=(None, object()),
                database=database,
            )
        )
    assert error.value.status == 403
