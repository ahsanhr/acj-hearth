import pytest
from app.schemas.board import BoardCreate, BoardUpdate
from app.schemas.task import TaskCreate, TaskUpdate
from app.schemas.todo_list import TodoListCreate, TodoListUpdate
from bson import ObjectId
from pydantic import ValidationError


def test_resource_titles_trim_unicode_whitespace_and_keep_codepoint_length():
    user_id = ObjectId()
    assert (
        BoardCreate(boardName="\u2003Café 🪵\u2003", createdBy=user_id).boardName
        == "Café 🪵"
    )
    assert TodoListCreate(ownerID=user_id, title="\tPlan ").title == "Plan"
    assert TaskCreate(title="  Ship 🧪  ").title == "Ship 🧪"
    assert TaskCreate(title="😀" * 128).title == "😀" * 128


@pytest.mark.parametrize(
    "model,fields",
    [
        (BoardCreate, {"boardName": "\u2003\t", "createdBy": ObjectId()}),
        (BoardUpdate, {"boardName": "  \u00a0"}),
        (TodoListCreate, {"ownerID": ObjectId(), "title": " \n "}),
        (TodoListUpdate, {"title": "\u2003"}),
        (TaskCreate, {"title": "\t\n"}),
        (TaskUpdate, {"title": "  "}),
    ],
)
def test_resource_titles_reject_blank_after_trimming(model, fields):
    with pytest.raises(ValidationError):
        model.model_validate(fields)


@pytest.mark.parametrize(
    "model,fields",
    [
        (BoardCreate, {"boardName": "x" * 129, "createdBy": ObjectId()}),
        (BoardUpdate, {"boardName": "x" * 129}),
        (TodoListCreate, {"ownerID": ObjectId(), "title": "x" * 129}),
        (TodoListUpdate, {"title": "x" * 129}),
        (TaskCreate, {"title": "x" * 129}),
        (TaskUpdate, {"title": "x" * 129}),
    ],
)
def test_resource_titles_enforce_128_codepoint_limit(model, fields):
    with pytest.raises(ValidationError):
        model.model_validate(fields)


@pytest.mark.parametrize(
    "model,fields,field",
    [
        (
            BoardCreate,
            {"boardName": f" {'x' * 128} ", "createdBy": ObjectId()},
            "boardName",
        ),
        (BoardUpdate, {"boardName": f" {('x' * 128)} "}, "boardName"),
        (TodoListCreate, {"ownerID": ObjectId(), "title": f" {('x' * 128)} "}, "title"),
        (TodoListUpdate, {"title": f" {('x' * 128)} "}, "title"),
        (TaskCreate, {"title": f" {('x' * 128)} "}, "title"),
        (TaskUpdate, {"title": f" {('x' * 128)} "}, "title"),
    ],
)
def test_resource_titles_check_length_after_trimming(model, fields, field):
    assert len(getattr(model.model_validate(fields), field)) == 128


def test_board_member_count_is_bounded():
    with pytest.raises(ValidationError):
        BoardCreate(
            boardName="Team",
            createdBy=ObjectId(),
            members=[ObjectId() for _ in range(1001)],
        )


def test_task_description_limit_and_strict_completion_flag():
    assert len(TaskCreate(title="Task", description="d" * 5000).description) == 5000
    with pytest.raises(ValidationError):
        TaskCreate(title="Task", description="d" * 5001)
    with pytest.raises(ValidationError):
        TaskUpdate.model_validate({"completed": "false"})
    with pytest.raises(ValidationError):
        TaskUpdate.model_validate({"completed": 0})
    assert TaskUpdate.model_validate({"completed": False}).completed is False


def test_task_update_requires_changes_and_allows_clearing_due_date():
    with pytest.raises(ValidationError):
        TaskUpdate.model_validate({})
    assert TaskUpdate.model_validate({"dueDate": None}).model_fields_set == {"dueDate"}
