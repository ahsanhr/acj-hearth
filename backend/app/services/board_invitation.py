"""Secure invitation creation for HEARTH boards."""

import hashlib
import secrets
from datetime import timedelta

from app.core import odm
from app.core.database import db
from app.core.security import utcnow
from app.services.auth import AuthError
from app.services.blocking import require_not_blocked
from app.services.resources import ResourceAccess, invitation_links_enabled, parse_id

INVITATION_LIFETIME = timedelta(days=7)


async def create_board_invitation(board_id, *, identity, database=None):
    database = db if database is None else database
    access = ResourceAccess(database)
    board_id = parse_id(board_id)

    async def create(tx):
        actor = await access.actor(identity, tx)
        board = await access.board(board_id, actor, tx)

        if actor != board["createdBy"]:
            raise AuthError(
                403,
                "forbidden",
                "Only the board creator can generate invitations.",
            )

        if not await invitation_links_enabled(database, board_id, tx=tx):
            raise AuthError(
                403,
                "invitations_disabled",
                "Invitation links are disabled for this board.",
            )

        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        expires_at = utcnow() + INVITATION_LIFETIME

        result = await odm.insert_one(
            database,
            "board_invitations",
            {
                "boardID": board_id,
                "token_hash": token_hash,
                "createdBy": actor,
                "expiresAt": expires_at,
                "revoked": False,
                "createdAt": utcnow(),
            },
            session=tx,
        )

        return {
            "id": str(result.inserted_id),
            "token": token,
            "boardID": str(board_id),
            "expiresAt": expires_at.isoformat(),
        }

    return await access.auth.transaction(create)


async def list_board_invitations(board_id, *, identity, database=None):
    database = db if database is None else database
    access = ResourceAccess(database)
    board_id = parse_id(board_id)

    async def list_items():
        actor = await access.actor(identity, write=False)
        board = await access.board(board_id, actor, write=False)
        if actor != board["createdBy"]:
            raise AuthError(
                403, "forbidden", "Only the board creator can manage invitations."
            )
        rows = await odm.find_many(
            database,
            "board_invitations",
            {"boardID": board_id},
            sort=[("createdAt", -1)],
            limit=1000,
        )
        return [
            {
                "id": str(row["_id"]),
                "boardID": str(board_id),
                "createdAt": row["createdAt"].isoformat(),
                "expiresAt": row["expiresAt"].isoformat(),
                "revoked": row["revoked"],
            }
            for row in rows
        ]

    return await list_items()


async def revoke_board_invitation(board_id, invitation_id, *, identity, database=None):
    database = db if database is None else database
    access = ResourceAccess(database)
    board_id = parse_id(board_id)
    invitation_id = parse_id(invitation_id)

    async def revoke(tx):
        actor = await access.actor(identity, tx)
        board = await access.board(board_id, actor, tx)
        if actor != board["createdBy"]:
            raise AuthError(
                403, "forbidden", "Only the board creator can manage invitations."
            )
        result = await database.board_invitations.update_one(
            {"_id": invitation_id, "boardID": board_id},
            {"$set": {"revoked": True}},
            session=tx,
        )
        if not result.matched_count:
            raise AuthError(404, "invitation_not_found", "Invitation not found.")
        return {"id": str(invitation_id), "revoked": True}

    return await access.auth.transaction(revoke)


async def accept_board_invitation(token, *, identity, database=None):
    database = db if database is None else database
    access = ResourceAccess(database)

    if not isinstance(token, str) or not token:
        raise AuthError(400, "invalid_invitation", "Invalid invitation link.")

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()

    async def accept(tx):
        actor = await access.actor(identity, tx)

        invitation = await odm.find_one(
            database,
            "board_invitations",
            {
                "token_hash": token_hash,
                "revoked": False,
                "expiresAt": {"$gt": utcnow()},
            },
            session=tx,
        )

        if invitation is None:
            raise AuthError(
                404,
                "invitation_not_found",
                "Invitation is invalid or expired.",
            )

        board = await database.boards.find_one_and_update(
            {"_id": invitation["boardID"]},
            {
                "$addToSet": {"members": actor},
                "$inc": {"mutation_serial": 1},
            },
            session=tx,
        )

        if board is None:
            raise AuthError(
                404,
                "board_not_found",
                "This board no longer exists.",
            )

        await require_not_blocked(database, actor, board["createdBy"], tx)

        if not await invitation_links_enabled(database, invitation["boardID"], tx=tx):
            raise AuthError(
                403,
                "invitations_disabled",
                "Invitation links are disabled for this board.",
            )

        return {
            "boardID": str(invitation["boardID"]),
            "message": "Successfully joined the board.",
        }

    return await access.auth.transaction(accept)
