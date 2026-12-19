from unittest.mock import AsyncMock

import pytest
from app.services import board
from bson import ObjectId


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, length):
        return self.rows[:length]


@pytest.mark.asyncio
async def test_snapshot_returns_bounded_first_task_page_and_stable_cursors(monkeypatch):
    board_id, list_id = ObjectId(), ObjectId()
    tasks = [
        {"_id": ObjectId(), "listID": list_id, "title": str(index)}
        for index in range(51)
    ]
    aggregate_rows = [
        {
            "_id": list_id,
            "boardID": board_id,
            "ownerID": ObjectId(),
            "title": "List",
            "task_page": tasks,
        }
    ]
    collection = AsyncMock()
    collection.aggregate = AsyncMock(return_value=Cursor(aggregate_rows))
    access = AsyncMock()
    access.actor = AsyncMock(return_value=ObjectId())
    access.board = AsyncMock()
    monkeypatch.setattr(board, "ResourceAccess", lambda _: access)
    result = await board.get_board_snapshot(
        str(board_id),
        identity=(object(), object()),
        database=type("DB", (), {"todo_lists": collection})(),
    )

    assert len(result["tasks"][str(list_id)]) == 50
    assert result["taskCursors"][str(list_id)] == str(tasks[49]["_id"])
    pipeline = collection.aggregate.call_args.args[0]
    assert pipeline[1] == {"$sort": {"_id": 1}}
    assert pipeline[2] == {"$limit": board.BOARD_LIST_LIMIT + 1}
    assert pipeline[3]["$lookup"]["pipeline"][-1] == {
        "$limit": board.BOARD_TASK_LIMIT + 1
    }
    access.board.assert_awaited_once_with(
        board_id, access.actor.return_value, write=False
    )


@pytest.mark.asyncio
async def test_snapshot_rejects_list_page_limits_over_bound(monkeypatch):
    access = AsyncMock()
    access.actor = AsyncMock(return_value=ObjectId())
    access.board = AsyncMock()
    monkeypatch.setattr(board, "ResourceAccess", lambda _: access)
    with pytest.raises(board.AuthError) as error:
        await board.get_board_snapshot(
            str(ObjectId()),
            identity=(object(), object()),
            database=object(),
            list_limit=101,
        )
    assert error.value.status == 422
