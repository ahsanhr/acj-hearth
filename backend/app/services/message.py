"""Authorized message operations and bounded chronological conversation reads."""

import base64
import json

from bson import ObjectId
from pymongo import ReturnDocument

from app.core import odm
from app.core.database import db
from app.core.security import utcnow
from app.models.message import tombstone_document
from app.schemas.message import MessageCreate, MessageCursor, MessageUpdate
from app.services.auth import AuthError
from app.services.resources import ResourceAccess, parse_changes, parse_id


def public_message(message, author=None):
    # Never trust cached text/author fields once a message has been deleted.
    deleted = bool(message.get("deleted")) or author is None
    return {
        "id": str(message["_id"]),
        "listID": str(message["listID"]),
        "userID": None if deleted else str(message["userID"]),
        "author": "DELETED-USER" if deleted else author,
        "message": "message deleted" if deleted else message["message"],
        "createdAt": message["createdAt"],
        "deleted": deleted,
        "replyTo": str(message["replyTo"]) if message.get("replyTo") else None,
    }


async def create_message(list_id, changes, *, identity, database=None):
    database = db if database is None else database
    list_id = parse_id(list_id)
    payload = parse_changes(MessageCreate, changes)
    access = ResourceAccess(database)

    async def create(tx):
        actor = await access.actor(identity, tx)
        await access.todo_list(list_id, actor, tx)
        if payload.replyTo is not None and not await odm.find_one(
            database,
            "messages",
            {"_id": payload.replyTo, "listID": list_id},
            session=tx,
        ):
            raise AuthError(
                404, "message_not_found", "Reply target not found in this conversation."
            )
        # Match BSON millisecond precision in the initial response as well as
        # subsequent reads, edits and pagination cursors.
        created_at = utcnow()
        created_at = created_at.replace(
            microsecond=created_at.microsecond // 1000 * 1000
        )
        data = {
            "_id": ObjectId(),
            "listID": list_id,
            "userID": actor,
            "createdAt": created_at,
            "deleted": False,
            **payload.model_dump(),
        }
        await odm.insert_one(database, "messages", data, session=tx)
        author = await database.users.find_one({"_id": actor}, {"name": 1}, session=tx)
        return public_message(data, author["name"])

    return await access.auth.transaction(create)


async def update_message(message_id, changes, *, identity, database=None):
    database = db if database is None else database
    message_id = parse_id(message_id)
    payload = parse_changes(MessageUpdate, changes)
    access = ResourceAccess(database)

    async def update(tx):
        actor = await access.actor(identity, tx)
        message = await odm.find_one(
            database, "messages", {"_id": message_id}, session=tx
        )
        if message is None:
            raise AuthError(404, "message_not_found", "Message not found.")
        await access.todo_list(message["listID"], actor, tx)
        if message.get("deleted"):
            raise AuthError(
                409, "message_deleted", "Deleted messages cannot be restored."
            )
        if message["userID"] != actor:
            raise AuthError(403, "forbidden", "Only the author can edit a message.")
        updated = await database.messages.find_one_and_update(
            {"_id": message_id, "userID": actor, "deleted": {"$ne": True}},
            {"$set": {"message": payload.message}},
            return_document=ReturnDocument.AFTER,
            session=tx,
        )
        if updated is None:
            raise AuthError(
                409, "message_deleted", "Deleted messages cannot be restored."
            )
        author = await database.users.find_one({"_id": actor}, {"name": 1}, session=tx)
        return public_message(updated, author["name"])

    return await access.auth.transaction(update)


async def delete_message(message_id, *, identity, database=None):
    database = db if database is None else database
    message_id = parse_id(message_id)
    access = ResourceAccess(database)

    async def delete(tx):
        actor = await access.actor(identity, tx)
        message = await odm.find_one(
            database, "messages", {"_id": message_id}, session=tx
        )
        if message is None:
            raise AuthError(404, "message_not_found", "Message not found.")
        await access.todo_list(message["listID"], actor, tx)
        if message.get("deleted"):
            raise AuthError(
                409, "message_deleted", "Deleted messages cannot be restored."
            )
        if message["userID"] != actor:
            raise AuthError(403, "forbidden", "Only the author can delete a message.")
        tombstone = tombstone_document(message)
        result = await database.messages.replace_one(
            {"_id": message_id, "userID": actor, "deleted": {"$ne": True}},
            tombstone,
            session=tx,
        )
        if result.matched_count != 1:
            raise AuthError(
                409, "message_deleted", "Deleted messages cannot be restored."
            )
        return public_message(tombstone)

    return await access.auth.transaction(delete)


def encode_cursor(message):
    payload = {
        "listID": str(message["listID"]),
        "id": str(message["_id"]),
        "createdAt": message["createdAt"].isoformat(),
    }
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


def decode_cursor(raw, list_id):
    try:
        if not isinstance(raw, str) or not 1 <= len(raw) <= 1024:
            raise ValueError("Invalid cursor length")
        decoded = base64.b64decode(
            raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True
        )
        position = MessageCursor.model_validate(json.loads(decoded))
        if position.listID != list_id:
            raise ValueError("Cursor belongs to a different conversation")
        return position
    except ValueError:
        raise AuthError(400, "invalid_cursor", "Invalid conversation cursor.") from None


async def get_list_messages(list_id, *, identity, database=None, limit=50, cursor=None):
    database = db if database is None else database
    list_id = parse_id(list_id)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise AuthError(422, "validation_error", "Invalid request fields.")
    position = decode_cursor(cursor, list_id) if cursor is not None else None
    access = ResourceAccess(database)
    actor = await access.actor(identity, write=False)
    await access.todo_list(list_id, actor, write=False)
    query = {"listID": list_id}
    if position is not None:
        query["$or"] = [
            {"createdAt": {"$gt": position.createdAt}},
            {"createdAt": position.createdAt, "_id": {"$gt": position.id}},
        ]
    messages = await odm.find_many(
        database,
        "messages",
        query,
        sort=[("createdAt", 1), ("_id", 1)],
        limit=limit + 1,
    )
    has_more = len(messages) > limit
    messages = messages[:limit]
    authors = {
        row["userID"]
        for row in messages
        if not row.get("deleted") and row.get("userID")
    }
    names = {
        user["_id"]: user["name"]
        async for user in database.users.find(
            {"_id": {"$in": list(authors)}},
            {"name": 1},
        )
    }
    return {
        "items": [
            public_message(row, names.get(row.get("userID"))) for row in messages
        ],
        "nextCursor": encode_cursor(messages[-1]) if has_more else None,
    }
