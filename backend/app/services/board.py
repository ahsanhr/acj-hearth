from bson import ObjectId
from pymongo.errors import PyMongoError

from app.core import odm
from app.core.database import db
from app.core.security import utcnow
from app.schemas.board import BoardCreate, BoardUpdate
from app.services.auth import AuthError
from app.services.resources import (
    ResourceAccess,
    invitation_links_enabled,
    parse_changes,
    parse_id,
    public_document,
    require_board_additions,
)

BOARD_LIST_LIMIT = 100
BOARD_TASK_LIMIT = 50
BOARD_PAGE_LIMIT = 100


async def get_all_boards(*, identity, database=None):
    database = db if database is None else database
    access = ResourceAccess(database)
    actor = await access.actor(identity, write=False)
    rows = await odm.find_many(
        database,
        "boards",
        {"$or": [{"members": actor}, {"createdBy": actor}]},
        sort=[("_id", 1)],
        limit=BOARD_PAGE_LIMIT,
    )
    return [public_document(board) for board in rows]


async def get_board_page(
    *, identity, database=None, cursor=None, limit=BOARD_PAGE_LIMIT
):
    database = db if database is None else database
    access = ResourceAccess(database)
    actor = await access.actor(identity, write=False)
    if not 1 <= limit <= BOARD_PAGE_LIMIT:
        raise AuthError(422, "validation_error", "Invalid request fields.")
    query = {"$or": [{"members": actor}, {"createdBy": actor}]}
    if cursor is not None:
        query["_id"] = {"$gt": parse_id(cursor)}
    rows = await odm.find_many(
        database, "boards", query, sort=[("_id", 1)], limit=limit + 1
    )
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [public_document(row) for row in rows],
        "nextCursor": str(rows[-1]["_id"]) if has_more and rows else None,
    }


async def get_board(board_id, *, identity, database=None):
    database = db if database is None else database
    access = ResourceAccess(database)
    board_id = parse_id(board_id)
    actor = await access.actor(identity, write=False)
    return public_document(await access.board(board_id, actor, write=False))


async def get_board_snapshot(
    board_id, *, identity, database=None, lists_cursor=None, list_limit=BOARD_LIST_LIMIT
):
    """Return authorized board descendants with bounded lists and first task pages."""
    database = db if database is None else database
    access = ResourceAccess(database)
    board_id = parse_id(board_id)
    actor = await access.actor(identity, write=False)
    await access.board(board_id, actor, write=False)
    if not 1 <= list_limit <= BOARD_LIST_LIMIT:
        raise AuthError(422, "validation_error", "Invalid request fields.")
    query = {"boardID": board_id}
    if lists_cursor is not None:
        query["_id"] = {"$gt": parse_id(lists_cursor)}
    pipeline = [
        {"$match": query},
        {"$sort": {"_id": 1}},
        {"$limit": list_limit + 1},
        {
            "$lookup": {
                "from": "tasks",
                "let": {"parent_list": "$_id"},
                "pipeline": [
                    {"$match": {"$expr": {"$eq": ["$listID", "$$parent_list"]}}},
                    {"$sort": {"_id": 1}},
                    {"$limit": BOARD_TASK_LIMIT + 1},
                ],
                "as": "task_page",
            }
        },
    ]
    try:
        cursor = await database.todo_lists.aggregate(pipeline)
        rows = await cursor.to_list(length=list_limit + 1)
        task_errors = []
    except PyMongoError:
        rows = await odm.find_many(
            database,
            "todo_lists",
            query,
            sort=[("_id", 1)],
            limit=list_limit + 1,
        )
        task_errors = [str(row["_id"]) for row in rows[:list_limit]]
    has_more_lists = len(rows) > list_limit
    rows = rows[:list_limit]
    lists = [
        {key: value for key, value in row.items() if key != "task_page"} for row in rows
    ]
    tasks, task_cursors = {}, {}
    for row in rows:
        list_id = str(row["_id"])
        page = row.get("task_page", [])
        tasks[list_id] = [public_document(task) for task in page[:BOARD_TASK_LIMIT]]
        if len(page) > BOARD_TASK_LIMIT:
            task_cursors[list_id] = str(page[BOARD_TASK_LIMIT - 1]["_id"])
    return {
        "lists": [public_document(row) for row in lists],
        "tasks": tasks,
        "taskCursors": task_cursors,
        "taskErrors": task_errors,
        "listsCursor": str(lists[-1]["_id"]) if has_more_lists and lists else None,
        "ownsList": await database.todo_lists.find_one(
            {"boardID": board_id, "ownerID": actor}, {"_id": 1}
        )
        is not None,
    }


async def create_board(board: BoardCreate, *, identity, database=None):
    database = db if database is None else database
    access = ResourceAccess(database)
    data = board.model_dump()
    members = sorted({data["createdBy"], *data["members"]})
    data.update(_id=ObjectId(), members=members, mutation_serial=0, createdAt=utcnow())

    async def create(tx):
        actor = await access.actor(identity, tx, referenced_users=members)
        if actor != data["createdBy"]:
            raise AuthError(403, "forbidden", "A board must be owned by its creator.")
        await require_board_additions(database, actor, members, tx=tx)
        await odm.insert_one(database, "boards", data, session=tx)
        return public_document(data)

    return await access.auth.transaction(create)


async def update_board(board_id, changes, *, identity, database=None):
    database = db if database is None else database
    access = ResourceAccess(database)
    board_id = parse_id(board_id)
    payload = parse_changes(BoardUpdate, changes)
    submitted = payload.model_dump(exclude_unset=True)

    async def update(tx):
        actor = await access.actor(identity, tx, referenced_users=payload.members or [])
        board = await access.board(board_id, actor, tx)
        if actor != board["createdBy"]:
            raise AuthError(
                403, "forbidden", "Only the board owner can manage membership."
            )
        fields = dict(submitted)
        if "members" in fields:
            fields["members"] = sorted({actor, *fields["members"]})
            await require_board_additions(
                database, actor, fields["members"], board.get("members", ()), tx=tx
            )
        if "allowInviteLinks" in fields:
            allowed = fields.pop("allowInviteLinks")
            await database.board_preferences.update_one(
                {"_id": board_id},
                {"$set": {"allowInviteLinks": allowed}},
                upsert=True,
                session=tx,
            )
            if not allowed:
                await database.board_invitations.update_many(
                    {"boardID": board_id, "revoked": False},
                    {"$set": {"revoked": True}},
                    session=tx,
                )
        if fields:
            await database.boards.update_one(
                {"_id": board_id}, {"$set": fields}, session=tx
            )
        result = {**board, **fields}
        if "allowInviteLinks" in submitted:
            result["allowInviteLinks"] = submitted["allowInviteLinks"]
        return public_document(result)

    return await access.auth.transaction(update)


async def get_board_settings(board_id, *, identity, database=None):
    database = db if database is None else database
    access = ResourceAccess(database)
    board_id = parse_id(board_id)
    actor = await access.actor(identity, write=False)
    board = await access.board(board_id, actor, write=False)
    if actor != board["createdBy"]:
        raise AuthError(403, "forbidden", "Only the board owner can manage settings.")
    return {"allowInviteLinks": await invitation_links_enabled(database, board_id)}
