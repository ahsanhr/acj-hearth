"""Per-account blocking, serialized with requests through participant accounts."""

from datetime import timedelta

from pymongo import ReturnDocument

from app.core import odm
from app.core.security import utcnow
from app.services.auth import AuthError
from app.services.resources import ResourceAccess, parse_id


def blocked_lookup(actor):
    return {
        "$lookup": {
            "from": "user_blocks",
            "let": {"person": "$_id"},
            "pipeline": [
                {
                    "$match": {
                        "$expr": {
                            "$or": [
                                {
                                    "$and": [
                                        {"$eq": ["$blockerID", actor]},
                                        {"$eq": ["$blockedID", "$$person"]},
                                    ]
                                },
                                {
                                    "$and": [
                                        {"$eq": ["$blockedID", actor]},
                                        {"$eq": ["$blockerID", "$$person"]},
                                    ]
                                },
                            ]
                        }
                    }
                },
                {"$limit": 1},
                {"$project": {"_id": 1}},
            ],
            "as": "blocked",
        }
    }


async def require_not_blocked(database, first, second, tx=None):
    row = await odm.find_one(
        database,
        "user_blocks",
        {
            "$or": [
                {"blockerID": first, "blockedID": second},
                {"blockerID": second, "blockedID": first},
            ]
        },
        session=tx,
    )
    if row:
        raise AuthError(
            403, "connection_unavailable", "You cannot connect with this user."
        )


async def block_user(database, identity, target):
    target = parse_id(target)
    uid = identity[0]["_id"]
    if target == uid:
        raise AuthError(400, "invalid_block", "You cannot block yourself.")
    access = ResourceAccess(database)

    async def block(tx):
        # Removal/blocking may target a disabled account. Lock both accounts in
        # the same order as friendship/invitation writes, without reactivating it.
        for person in sorted((uid, target)):
            if person == uid:
                await access.actor(identity, tx)
            else:
                found = await database.users.find_one_and_update(
                    {"_id": target},
                    {"$inc": {"auth_serial": 1}},
                    projection={"_id": 1},
                    session=tx,
                    return_document=ReturnDocument.AFTER,
                )
                if not found:
                    raise AuthError(404, "user_not_found", "User not found.")
        key = {"blockerID": uid, "blockedID": target}
        if not await odm.find_one(database, "user_blocks", key, session=tx):
            await odm.insert_one(
                database, "user_blocks", {**key, "createdAt": utcnow()}, session=tx
            )
        left, right = sorted((uid, target))
        await database.friendships.update_many(
            # Keep declined/cancelled history (and its re-request cooldown) intact.
            {
                "leftID": left,
                "rightID": right,
                "status": {"$in": ["pending", "accepted"]},
            },
            {
                "$set": {
                    "status": "removed",
                    "updatedAt": utcnow(),
                    "expiresAt": utcnow() + timedelta(days=30),
                }
            },
            session=tx,
        )
        await database.direct_board_invitations.update_many(
            {
                "status": "pending",
                "$or": [
                    {"senderID": uid, "recipientID": target},
                    {"senderID": target, "recipientID": uid},
                ],
            },
            {"$set": {"status": "cancelled", "updatedAt": utcnow()}},
            session=tx,
        )
        return {"status": "blocked"}

    return await access.auth.transaction(block)


async def unblock_user(database, identity, target):
    target = parse_id(target)
    access = ResourceAccess(database)

    async def unblock(tx):
        actor = await access.actor(identity, tx)
        await database.user_blocks.delete_one(
            {"blockerID": actor, "blockedID": target}, session=tx
        )
        return {"status": "unblocked"}

    return await access.auth.transaction(unblock)


async def list_blocks(database, identity, cursor=None):
    actor = await ResourceAccess(database).actor(identity, write=False)
    query = {"blockerID": actor}
    if cursor:
        query["_id"] = {"$gt": parse_id(cursor)}
    rows = await odm.find_many(
        database, "user_blocks", query, sort=[("_id", 1)], limit=21
    )
    ids = [row["blockedID"] for row in rows[:20]]
    people = (
        await database.users.find({"_id": {"$in": ids}}, {"name": 1}).to_list(
            length=len(ids)
        )
        if ids
        else []
    )
    people = {
        row["_id"]: {"id": str(row["_id"]), "name": row["name"]} for row in people
    }
    return {
        "items": [
            {"id": str(row["_id"]), "person": people[row["blockedID"]]}
            for row in rows[:20]
            if row["blockedID"] in people
        ],
        "nextCursor": str(rows[19]["_id"]) if len(rows) > 20 else None,
    }
