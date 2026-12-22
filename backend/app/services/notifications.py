"""Unread counters and version-scoped read receipts for visible inbox items."""

from app.core.security import utcnow
from app.services.resources import ResourceAccess


async def _count(database, collection, match, person_field, *, board=False):
    pipeline = [
        {"$match": match},
        {
            "$lookup": {
                "from": "users",
                "localField": person_field,
                "foreignField": "_id",
                "as": "person",
            }
        },
        {"$match": {"person.disabled": False}},
    ]
    if board:
        pipeline.extend(
            [
                {
                    "$lookup": {
                        "from": "boards",
                        "localField": "boardID",
                        "foreignField": "_id",
                        "as": "board",
                    }
                },
                {
                    "$match": {
                        "$expr": {
                            "$eq": [
                                {"$arrayElemAt": ["$board.createdBy", 0]},
                                "$senderID",
                            ]
                        }
                    }
                },
            ]
        )
    pipeline.append({"$count": "count"})
    rows = await (
        await database[collection].aggregate(pipeline, maxTimeMS=2000)
    ).to_list(length=1)
    return rows[0]["count"] if rows else 0


async def unread_counts(database, identity):
    actor = await ResourceAccess(database).actor(identity, write=False)
    pending = {"status": "pending", "expiresAt": {"$gt": utcnow()}, "readAt": None}
    friends = await _count(
        database,
        "friendships",
        {
            **pending,
            "requestedBy": {"$ne": actor},
            "$or": [{"leftID": actor}, {"rightID": actor}],
        },
        "requestedBy",
    )
    boards = await _count(
        database,
        "direct_board_invitations",
        {**pending, "recipientID": actor},
        "senderID",
        board=True,
    )
    return {
        "friendRequests": friends,
        "boardInvitations": boards,
        "total": friends + boards,
    }


async def mark_read(database, identity, payload):
    access = ResourceAccess(database)
    if not payload.friend_requests and not payload.board_invitations:
        return {"marked": 0}

    async def mark(tx):
        actor = await access.actor(identity, tx, write=False)
        marked = 0
        for collection, items in (
            ("friendships", payload.friend_requests),
            ("direct_board_invitations", payload.board_invitations),
        ):
            if not items:
                continue
            versions = {
                "$or": [{"_id": item.id, "createdAt": item.createdAt} for item in items]
            }
            scope = (
                {"recipientID": actor}
                if collection == "direct_board_invitations"
                else {
                    "requestedBy": {"$ne": actor},
                    "$or": [{"leftID": actor}, {"rightID": actor}],
                }
            )
            result = await database[collection].update_many(
                {"$and": [scope, versions], "status": "pending", "readAt": None},
                {"$set": {"readAt": utcnow()}},
                session=tx,
            )
            marked += result.modified_count
        return {"marked": marked}

    return await access.auth.transaction(mark)
