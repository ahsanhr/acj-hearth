from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import current_identity, get_database
from app.schemas.message import MessageCreate, MessageUpdate
from app.services.message import (
    create_message,
    delete_message,
    get_list_messages,
    update_message,
)

router = APIRouter()
CurrentIdentity = Annotated[tuple, Depends(current_identity)]


@router.post("/", status_code=status.HTTP_201_CREATED)
async def add_message(
    list_id: str,
    changes: MessageCreate,
    identity: CurrentIdentity,
    database=Depends(get_database),
):
    return await create_message(list_id, changes, identity=identity, database=database)


@router.get("/")
async def get_messages(
    list_id: str,
    identity: CurrentIdentity,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: str | None = None,
    database=Depends(get_database),
):
    return await get_list_messages(
        list_id, identity=identity, limit=limit, cursor=cursor, database=database
    )


async def edit_message(
    message_id: str,
    changes: MessageUpdate,
    identity: CurrentIdentity,
    database=Depends(get_database),
):
    return await update_message(
        message_id, changes, identity=identity, database=database
    )


async def remove_message(
    message_id: str, identity: CurrentIdentity, database=Depends(get_database)
):
    return await delete_message(message_id, identity=identity, database=database)
