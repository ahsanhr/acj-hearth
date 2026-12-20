from fastapi import APIRouter

from app.api.v1.endpoints import (
    auth,
    boards,
    messages,
    social,
    tasks,
    todo_lists,
    users,
)

api_router = APIRouter()
api_router.include_router(social.router, tags=["social"])
api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(users.router, prefix="/users", tags=["users"])
api_router.include_router(
    messages.router, prefix="/lists/{list_id}/messages", tags=["messages"]
)
api_router.add_api_route(
    "/messages/{message_id}",
    messages.edit_message,
    methods=["PATCH"],
    tags=["messages"],
)
api_router.add_api_route(
    "/messages/{message_id}",
    messages.remove_message,
    methods=["DELETE"],
    tags=["messages"],
)

api_router.include_router(boards.router, prefix="/boards", tags=["boards"])

api_router.include_router(
    todo_lists.router, prefix="/boards/{board_id}/lists", tags=["todo-lists"]
)

api_router.include_router(tasks.router, prefix="/lists/{list_id}/tasks", tags=["tasks"])

api_router.add_api_route(
    "/lists/{list_id}",
    todo_lists.edit_todo_list,
    methods=["PATCH"],
    tags=["todo-lists"],
)

api_router.add_api_route(
    "/tasks/{task_id}", tasks.edit_task, methods=["PATCH"], tags=["tasks"]
)

api_router.add_api_route(
    "/tasks/{task_id}", tasks.remove_task, methods=["DELETE"], tags=["tasks"]
)
