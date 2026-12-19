from fastapi import APIRouter, Depends, status

from app.api.deps import current_identity, get_database
from app.schemas.board import BoardCreate
from app.services.board import create_board, get_all_boards
from app.services.board_invitation import (
    accept_board_invitation,
    create_board_invitation,
)

router = APIRouter()


@router.get("/")
async def get_boards(
    identity=Depends(current_identity), database=Depends(get_database)
):
    return await get_all_boards(identity=identity, database=database)


@router.post("/", status_code=status.HTTP_201_CREATED)
async def add_board(
    board: BoardCreate,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await create_board(board, identity=identity, database=database)


@router.post(
    "/{board_id}/invitations",
    status_code=status.HTTP_201_CREATED,
)
async def generate_board_invitation(
    board_id: str,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await create_board_invitation(
        board_id,
        identity=identity,
        database=database,
    )


@router.post("/invitations/{token}/accept")
async def join_board_with_invitation(
    token: str,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await accept_board_invitation(
        token,
        identity=identity,
        database=database,
    )
