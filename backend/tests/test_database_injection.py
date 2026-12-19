from unittest.mock import AsyncMock, MagicMock

from app.api.deps import current_identity
from app.core.config import Settings
from app.main import create_app
from bson import ObjectId
from fastapi.testclient import TestClient
from pydantic import SecretStr


def test_resource_read_routes_use_app_database(monkeypatch):
    from app.api.v1.endpoints import boards, messages, tasks, todo_lists

    database = MagicMock()
    settings = Settings(
        _env_file=None,
        AUTH_SIGNING_SECRET=SecretStr("a" * 48),
        AUTH_ALLOWED_ORIGINS=["https://app.example.com"],
    )
    app = create_app(settings, database, initialize_database=False)
    app.dependency_overrides[current_identity] = lambda: (ObjectId(), {})

    calls = {
        (boards, "get_all_boards"): AsyncMock(return_value=[]),
        (todo_lists, "get_board_todo_lists"): AsyncMock(return_value=[]),
        (tasks, "get_list_tasks"): AsyncMock(return_value=[]),
        (messages, "get_list_messages"): AsyncMock(
            return_value={"items": [], "nextCursor": None}
        ),
    }
    for (module, name), service in calls.items():
        monkeypatch.setattr(module, name, service)

    board_id = str(ObjectId())
    list_id = str(ObjectId())
    with TestClient(app, base_url="https://api.example.com") as client:
        responses = [
            client.get("/api/v1/boards/"),
            client.get(f"/api/v1/boards/{board_id}/lists/"),
            client.get(f"/api/v1/lists/{list_id}/tasks/"),
            client.get(f"/api/v1/lists/{list_id}/messages/"),
        ]

    assert [response.status_code for response in responses] == [200] * 4
    assert calls[(boards, "get_all_boards")].call_args.kwargs["database"] is database
    assert (
        calls[(todo_lists, "get_board_todo_lists")].call_args.kwargs["database"]
        is database
    )
    assert calls[(tasks, "get_list_tasks")].call_args.kwargs["database"] is database
    assert (
        calls[(messages, "get_list_messages")].call_args.kwargs["database"] is database
    )
