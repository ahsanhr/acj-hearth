"""Consensual friendships and private, owner-sent board invitation inboxes."""

import math
from datetime import timedelta

from bson import ObjectId
from pymongo import ReturnDocument

from app.core import odm
from app.core.name_search import (
    COLLECTION,
    INDEX_NAME,
    MIN_QUERY_CHARS,
    candidate_filter,
    normalize,
    verification_expr,
)
from app.core.security import utcnow
from app.schemas.social import SocialPreferences
from app.services.auth import AuthError
from app.services.blocking import blocked_lookup, require_not_blocked
from app.services.resources import ResourceAccess, parse_id

PAGE_SIZE = 20
DEFAULTS = SocialPreferences().model_dump()


def pair(first, second):
    left, right = sorted((first, second))
    return {"leftID": left, "rightID": right}


def _page_filter(query, cursor):
    return {**query, **({"_id": {"$gt": parse_id(cursor)}} if cursor else {})}


def _page(items, rows):
    return {
        "items": items,
        "nextCursor": str(rows[PAGE_SIZE - 1]["_id"])
        if len(rows) > PAGE_SIZE
        else None,
    }


async def preferences(database, uid, tx=None):
    row = await odm.find_one(database, "social_preferences", {"_id": uid}, session=tx)
    return {**DEFAULTS, **{key: row[key] for key in DEFAULTS if row and key in row}}


async def change_preferences(database, identity, payload):
    values = payload.model_dump(exclude_unset=True)
    if not values:
        raise AuthError(422, "validation_error", "Change a preference before saving.")
    access = ResourceAccess(database)

    async def change(tx):
        actor = await access.actor(identity, tx)
        before = await preferences(database, actor, tx)
        await database.social_preferences.update_one(
            {"_id": actor}, {"$set": values}, upsert=True, session=tx
        )
        return {**before, **values}

    return await access.auth.transaction(change)


async def _people(database, ids):
    if not ids:
        return {}
    rows = await database.users.find(
        {"_id": {"$in": list(ids)}, "disabled": False}, {"name": 1}
    ).to_list(length=len(ids))
    return {row["_id"]: {"id": str(row["_id"]), "name": row["name"]} for row in rows}


async def search_people(database, identity, query, cursor=None):
    actor = await ResourceAccess(database).actor(identity, write=False)
    query = query.strip()
    if not 2 <= len(query) <= 128:
        raise AuthError(
            422,
            "invalid_search",
            "Enter part of a display name (2–128 characters) or a full user ID.",
        )
    by_id = ObjectId.is_valid(query)
    normalized = normalize(query)
    if not by_id and len(normalized) < MIN_QUERY_CHARS:
        raise AuthError(
            422,
            "invalid_search",
            "Enter part of a display name (2–128 characters) or a full user ID.",
        )
    if by_id:
        if cursor:
            return {"items": [], "nextCursor": None}
        # Exact-ID lookup bypasses discovery opt-out but not blocks/disabled.
        source = database.users
        options = {}
        pipeline = [{"$match": {"_id": ObjectId(query), "disabled": False}}]
    else:
        # Candidates come from the derived user_search index (grams + _id order),
        # then the *current* user is joined so disabled accounts and stale
        # snapshots (name != indexed snapshot) are dropped before the limit.
        source = database[COLLECTION]
        # Simple binary collation must match the index; case folding is
        # precomputed in search_name, so no collation is needed.
        options = {"hint": INDEX_NAME}
        position = {"$ne": actor, **({"$gt": parse_id(cursor)} if cursor else {})}
        pipeline = [
            {
                "$match": {
                    **candidate_filter(normalized),
                    **verification_expr(normalized),
                    "_id": position,
                }
            },
            {"$sort": {"_id": 1}},
            {
                "$lookup": {
                    "from": "users",
                    "let": {"person": "$_id"},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$person"]}}},
                        {"$project": {"name": 1, "disabled": 1}},
                    ],
                    "as": "current",
                }
            },
            {
                "$match": {
                    "$expr": {
                        "$and": [
                            {
                                "$eq": [
                                    {"$arrayElemAt": ["$current.disabled", 0]},
                                    False,
                                ]
                            },
                            {"$eq": [{"$arrayElemAt": ["$current.name", 0]}, "$name"]},
                        ]
                    }
                }
            },
            {
                "$lookup": {
                    "from": "social_preferences",
                    "localField": "_id",
                    "foreignField": "_id",
                    "as": "preferences",
                }
            },
            {"$match": {"preferences.discoverable": {"$ne": False}}},
        ]
    pipeline.extend(
        [
            blocked_lookup(actor),
            {"$match": {"blocked": [], "_id": {"$ne": actor}}},
            {"$limit": PAGE_SIZE + 1},
            {"$project": {"name": 1}},
        ]
    )
    rows = await (await source.aggregate(pipeline, maxTimeMS=2000, **options)).to_list(
        length=PAGE_SIZE + 1
    )
    ids = [row["_id"] for row in rows[:PAGE_SIZE]]
    relationships = await odm.find_many(
        database,
        "friendships",
        {
            "$or": [
                {"leftID": actor, "rightID": {"$in": ids}},
                {"rightID": actor, "leftID": {"$in": ids}},
            ]
        },
        limit=PAGE_SIZE,
    )
    known = {}
    for row in relationships:
        other = row["rightID"] if row["leftID"] == actor else row["leftID"]
        state = row["status"]
        if state == "pending" and row.get("expiresAt") and row["expiresAt"] > utcnow():
            known[other] = "outgoing" if row["requestedBy"] == actor else "incoming"
        elif state == "accepted":
            known[other] = "friend"
    items = [
        {
            "id": str(row["_id"]),
            "name": row["name"],
            "relationship": known.get(row["_id"], "none"),
        }
        for row in rows[:PAGE_SIZE]
    ]
    return _page(items, rows)


def _cooldown(row):
    if row and row["status"] == "declined":
        remaining = (row["updatedAt"] + timedelta(days=1) - utcnow()).total_seconds()
        if remaining > 0:
            raise AuthError(
                429,
                "request_cooldown",
                "Please wait before inviting this person again.",
                retry_after=math.ceil(remaining),
            )


async def send_friend_request(database, identity, target):
    target = parse_id(target)
    if target == identity[0]["_id"]:
        raise AuthError(400, "invalid_friend", "You cannot add yourself as a friend.")
    access = ResourceAccess(database)

    async def send(tx):
        actor = await access.actor(identity, tx, referenced_users=(target,))
        await require_not_blocked(database, actor, target, tx)
        if not (await preferences(database, target, tx))["allow_friend_requests"]:
            raise AuthError(
                403, "requests_disabled", "This user is not accepting friend requests."
            )
        key = pair(actor, target)
        old = await odm.find_one(database, "friendships", key, session=tx)
        if old and old["status"] == "accepted":
            raise AuthError(409, "already_friends", "You are already friends.")
        if (
            old
            and old["status"] == "pending"
            and old.get("expiresAt")
            and old["expiresAt"] > utcnow()
        ):
            if old["requestedBy"] != actor:
                raise AuthError(
                    409,
                    "incoming_request",
                    "This person already sent you a request. Accept it in your inbox.",
                )
            return {"id": str(old["_id"]), "status": "pending"}
        _cooldown(old)
        now = utcnow()
        values = {
            **key,
            "requestedBy": actor,
            "status": "pending",
            "readAt": None,
            "createdAt": now,
            "updatedAt": now,
            "expiresAt": now + timedelta(days=30),
        }
        if old:
            await database.friendships.update_one(
                {"_id": old["_id"]}, {"$set": values}, session=tx
            )
            rid = old["_id"]
        else:
            rid = (
                await odm.insert_one(database, "friendships", values, session=tx)
            ).inserted_id
        return {"id": str(rid), "status": "pending"}

    return await access.auth.transaction(send)


async def list_friends(database, identity, view="friends", cursor=None):
    actor = await ResourceAccess(database).actor(identity, write=False)
    query = {
        "$or": [{"leftID": actor}, {"rightID": actor}],
        "status": "accepted" if view == "friends" else "pending",
    }
    if view != "friends":
        query.update(
            requestedBy=actor if view == "outgoing" else {"$ne": actor},
            expiresAt={"$gt": utcnow()},
        )
    rows = await odm.find_many(
        database,
        "friendships",
        _page_filter(query, cursor),
        sort=[("_id", 1)],
        limit=PAGE_SIZE + 1,
    )
    people = await _people(
        database,
        {
            row["rightID"] if row["leftID"] == actor else row["leftID"]
            for row in rows[:PAGE_SIZE]
        },
    )
    items = []
    for row in rows[:PAGE_SIZE]:
        person = people.get(row["rightID"] if row["leftID"] == actor else row["leftID"])
        if person:
            items.append(
                {
                    "id": str(row["_id"]),
                    "person": person,
                    "status": row["status"],
                    "createdAt": row["createdAt"].isoformat(),
                    "unread": view == "incoming" and row.get("readAt") is None,
                }
            )
    return _page(items, rows)


async def respond_friend_request(database, identity, request_id, action):
    actor = identity[0]["_id"]
    rid = parse_id(request_id)
    first = await odm.find_one(
        database,
        "friendships",
        {"_id": rid, "$or": [{"leftID": actor}, {"rightID": actor}]},
    )
    if not first:
        raise AuthError(404, "request_not_found", "Friend request not found.")
    other = first["rightID"] if first["leftID"] == actor else first["leftID"]
    access = ResourceAccess(database)

    async def respond(tx):
        await access.actor(
            identity, tx, referenced_users=(other,) if action == "accept" else ()
        )
        row = await odm.find_one(database, "friendships", {"_id": rid}, session=tx)
        if action == "accept":
            await require_not_blocked(database, actor, other, tx)
        outgoing = row and row["requestedBy"] == actor
        if not row or outgoing != (action == "cancel"):
            raise AuthError(
                403, "forbidden", "You cannot perform this action on that request."
            )
        if (
            row["status"] != "pending"
            or not row.get("expiresAt")
            or row["expiresAt"] <= utcnow()
        ):
            raise AuthError(
                409, "request_unavailable", "This request is no longer pending."
            )
        status = {"accept": "accepted", "decline": "declined", "cancel": "cancelled"}[
            action
        ]
        changes = {"$set": {"status": status, "updatedAt": utcnow()}}
        if action == "accept":
            changes["$unset"] = {"expiresAt": ""}
        else:
            changes["$set"]["expiresAt"] = utcnow() + timedelta(days=1)
        await database.friendships.update_one(
            {"_id": rid},
            changes,
            session=tx,
        )
        return {"id": str(rid), "status": status}

    return await access.auth.transaction(respond)


async def remove_friend(database, identity, target):
    target = parse_id(target)
    access = ResourceAccess(database)

    async def remove(tx):
        actor = await access.actor(identity, tx)
        result = await database.friendships.update_one(
            {**pair(actor, target), "status": "accepted"},
            {
                "$set": {
                    "status": "removed",
                    "updatedAt": utcnow(),
                    "expiresAt": utcnow() + timedelta(days=30),
                }
            },
            session=tx,
        )
        if not result.matched_count:
            raise AuthError(404, "friend_not_found", "Friend not found.")
        await database.direct_board_invitations.update_many(
            {
                "status": "pending",
                "$or": [
                    {"senderID": actor, "recipientID": target},
                    {"senderID": target, "recipientID": actor},
                ],
            },
            {"$set": {"status": "cancelled", "updatedAt": utcnow()}},
            session=tx,
        )
        return {"status": "removed"}

    return await access.auth.transaction(remove)


async def _allow_invitation(database, sender, recipient, tx):
    await require_not_blocked(database, sender, recipient, tx)
    policy = (await preferences(database, recipient, tx))["board_invites"]
    if policy == "anyone":
        return
    if policy == "friends" and await odm.find_one(
        database,
        "friendships",
        {**pair(sender, recipient), "status": "accepted"},
        session=tx,
    ):
        return
    raise AuthError(
        403,
        "invitation_not_allowed",
        "This user's board invitation preference does not allow this invitation.",
    )


async def send_board_invitation(database, identity, board_id, target):
    bid, target = parse_id(board_id), parse_id(target)
    if target == identity[0]["_id"]:
        raise AuthError(400, "invalid_invitation", "You already own this board.")
    access = ResourceAccess(database)

    async def send(tx):
        actor = await access.actor(identity, tx, referenced_users=(target,))
        board = await access.board(bid, actor, tx)
        if board["createdBy"] != actor:
            raise AuthError(403, "forbidden", "Only the board owner can invite people.")
        if target in board.get("members", []):
            raise AuthError(
                409, "already_member", "This user is already a board member."
            )
        await _allow_invitation(database, actor, target, tx)
        old = await odm.find_one(
            database,
            "direct_board_invitations",
            {"boardID": bid, "recipientID": target},
            session=tx,
        )
        if old and old["status"] == "pending" and old["expiresAt"] > utcnow():
            return {"id": str(old["_id"]), "status": "pending"}
        _cooldown(old)
        now = utcnow()
        values = {
            "boardID": bid,
            "senderID": actor,
            "recipientID": target,
            "status": "pending",
            "readAt": None,
            "createdAt": now,
            "updatedAt": now,
            "expiresAt": now + timedelta(days=7),
        }
        if old:
            await database.direct_board_invitations.update_one(
                {"_id": old["_id"]}, {"$set": values}, session=tx
            )
            rid = old["_id"]
        else:
            rid = (
                await odm.insert_one(
                    database, "direct_board_invitations", values, session=tx
                )
            ).inserted_id
        return {"id": str(rid), "status": "pending"}

    return await access.auth.transaction(send)


async def list_board_invitations(database, identity, direction="incoming", cursor=None):
    actor = await ResourceAccess(database).actor(identity, write=False)
    query = {
        "recipientID" if direction == "incoming" else "senderID": actor,
        "status": "pending",
        "expiresAt": {"$gt": utcnow()},
    }
    rows = await odm.find_many(
        database,
        "direct_board_invitations",
        _page_filter(query, cursor),
        sort=[("_id", 1)],
        limit=PAGE_SIZE + 1,
    )
    ids = {
        row["senderID"] if direction == "incoming" else row["recipientID"]
        for row in rows[:PAGE_SIZE]
    }
    people = await _people(database, ids)
    bids = {row["boardID"] for row in rows[:PAGE_SIZE]}
    boards = (
        await database.boards.find(
            {"_id": {"$in": list(bids)}}, {"boardName": 1, "createdBy": 1}
        ).to_list(length=len(bids))
        if bids
        else []
    )
    boards = {row["_id"]: row for row in boards}
    items = []
    for row in rows[:PAGE_SIZE]:
        board = boards.get(row["boardID"])
        person = people.get(
            row["senderID"] if direction == "incoming" else row["recipientID"]
        )
        if board and person and board["createdBy"] == row["senderID"]:
            items.append(
                {
                    "id": str(row["_id"]),
                    "boardID": str(row["boardID"]),
                    "boardName": board["boardName"],
                    "person": person,
                    "expiresAt": row["expiresAt"].isoformat(),
                    "createdAt": row["createdAt"].isoformat(),
                    "unread": direction == "incoming" and row.get("readAt") is None,
                }
            )
    return _page(items, rows)


async def respond_board_invitation(database, identity, invitation_id, action):
    actor = identity[0]["_id"]
    rid = parse_id(invitation_id)
    first = await odm.find_one(
        database,
        "direct_board_invitations",
        {"_id": rid, "senderID" if action == "cancel" else "recipientID": actor},
    )
    if not first:
        raise AuthError(404, "invitation_not_found", "Board invitation not found.")
    other = first["recipientID"] if action == "cancel" else first["senderID"]
    access = ResourceAccess(database)

    async def respond(tx):
        await access.actor(
            identity, tx, referenced_users=(other,) if action == "accept" else ()
        )
        row = await odm.find_one(
            database, "direct_board_invitations", {"_id": rid}, session=tx
        )
        if not row or row["status"] != "pending" or row["expiresAt"] <= utcnow():
            raise AuthError(
                409, "invitation_unavailable", "This invitation is no longer pending."
            )
        board = await database.boards.find_one_and_update(
            {"_id": row["boardID"], "createdBy": row["senderID"]},
            {"$inc": {"mutation_serial": 1}},
            session=tx,
            return_document=ReturnDocument.AFTER,
        )
        if not board:
            raise AuthError(
                404, "board_not_found", "This board is no longer available."
            )
        if action == "accept":
            await _allow_invitation(database, row["senderID"], actor, tx)
            await database.boards.update_one(
                {"_id": board["_id"]}, {"$addToSet": {"members": actor}}, session=tx
            )
        status = {"accept": "accepted", "decline": "declined", "cancel": "cancelled"}[
            action
        ]
        changes = {"status": status, "updatedAt": utcnow()}
        if action == "decline":
            changes["expiresAt"] = utcnow() + timedelta(days=1)
        await database.direct_board_invitations.update_one(
            {"_id": rid},
            {"$set": changes},
            session=tx,
        )
        return {"id": str(rid), "status": status, "boardID": str(row["boardID"])}

    return await access.auth.transaction(respond)
