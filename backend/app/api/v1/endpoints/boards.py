from fastapi import APIRouter, Depends, status

from app.api.deps import current_identity, get_database
from app.schemas.board import BoardCreate, BoardUpdate
from app.schemas.invitation import InvitationAccept
from app.services.board import (
    create_board,
    get_all_boards,
    get_board,
    get_board_page,
    get_board_settings,
    get_board_snapshot,
    update_board,
)
from app.services.board_invitation import (
    accept_board_invitation,
    create_board_invitation,
    list_board_invitations,
    revoke_board_invitation,
)

router = APIRouter()


@router.get("/{board_id}/settings")
async def board_settings(
    board_id: str,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await get_board_settings(board_id, identity=identity, database=database)


@router.get("/page")
async def board_page(
    cursor: str | None = None,
    limit: int = 100,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await get_board_page(
        identity=identity, database=database, cursor=cursor, limit=limit
    )


@router.get("/{board_id}/snapshot")
async def board_snapshot(
    board_id: str,
    lists_cursor: str | None = None,
    list_limit: int = 100,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await get_board_snapshot(
        board_id,
        identity=identity,
        database=database,
        lists_cursor=lists_cursor,
        list_limit=list_limit,
    )


@router.get("/{board_id}")
async def board_metadata(
    board_id: str,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await get_board(board_id, identity=identity, database=database)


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


@router.patch("/{board_id}")
async def edit_board(
    board_id: str,
    changes: BoardUpdate,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await update_board(board_id, changes, identity=identity, database=database)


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


@router.get("/{board_id}/invitations")
async def get_board_invitations(
    board_id: str,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await list_board_invitations(board_id, identity=identity, database=database)


@router.delete("/{board_id}/invitations/{invitation_id}")
async def delete_board_invitation(
    board_id: str,
    invitation_id: str,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await revoke_board_invitation(
        board_id, invitation_id, identity=identity, database=database
    )


@router.post("/invitations/accept")
async def join_board_with_invitation(
    request: InvitationAccept,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await accept_board_invitation(
        request.token,
        identity=identity,
        database=database,
    )
