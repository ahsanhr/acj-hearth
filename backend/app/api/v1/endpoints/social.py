from typing import Literal

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import current_identity, get_database
from app.core.abuse import resolve
from app.schemas.social import PersonTarget, SeenNotifications, SocialPreferences
from app.services import blocking, notifications, social

router = APIRouter()


async def _limit(request, identity, scope, count=30):
    await resolve(
        request.app.state.abuse_limiter.check(
            (f"social:{scope}:{identity[0]['_id']}",), (count,)
        )
    )


@router.get("/users/search")
async def search_users(
    request: Request,
    q: str = Query(min_length=2, max_length=128),
    cursor: str | None = None,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    await _limit(request, identity, "search", 60)
    return await social.search_people(database, identity, q, cursor)


@router.get("/users/me/social-preferences", response_model=SocialPreferences)
async def social_preferences(
    identity=Depends(current_identity), database=Depends(get_database)
):
    return await social.preferences(database, identity[0]["_id"])


@router.patch("/users/me/social-preferences", response_model=SocialPreferences)
async def update_social_preferences(
    payload: SocialPreferences,
    request: Request,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    await _limit(request, identity, "preferences")
    return await social.change_preferences(database, identity, payload)


@router.get("/friends")
async def friends(
    view: Literal["friends", "incoming", "outgoing"] = "friends",
    cursor: str | None = None,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await social.list_friends(database, identity, view, cursor)


@router.post("/friends/requests", status_code=201)
async def send_friend_request(
    payload: PersonTarget,
    request: Request,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    await _limit(request, identity, "friend-requests", 10)
    return await social.send_friend_request(database, identity, payload.user_id)


@router.post("/friends/requests/{request_id}/{action}")
async def respond_to_friend_request(
    request_id: str,
    action: Literal["accept", "decline", "cancel"],
    request: Request,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    await _limit(request, identity, "friend-actions")
    return await social.respond_friend_request(database, identity, request_id, action)


@router.delete("/friends/{user_id}")
async def remove_friend(
    user_id: str,
    request: Request,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    await _limit(request, identity, "friend-actions")
    return await social.remove_friend(database, identity, user_id)


@router.post("/boards/{board_id}/direct-invitations", status_code=201)
async def invite_to_board(
    board_id: str,
    payload: PersonTarget,
    request: Request,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    await _limit(request, identity, "board-invitations", 10)
    return await social.send_board_invitation(
        database, identity, board_id, payload.user_id
    )


@router.get("/board-invitations")
async def board_invitations(
    direction: Literal["incoming", "outgoing"] = "incoming",
    cursor: str | None = None,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await social.list_board_invitations(database, identity, direction, cursor)


@router.post("/board-invitations/{invitation_id}/{action}")
async def respond_to_board_invitation(
    invitation_id: str,
    action: Literal["accept", "decline", "cancel"],
    request: Request,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    await _limit(request, identity, "board-actions")
    return await social.respond_board_invitation(
        database, identity, invitation_id, action
    )


@router.get("/users/me/blocked")
async def blocked_users(
    cursor: str | None = None,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await blocking.list_blocks(database, identity, cursor)


@router.post("/users/{user_id}/block")
async def block_person(
    user_id: str,
    request: Request,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    await _limit(request, identity, "blocks")
    return await blocking.block_user(database, identity, user_id)


@router.delete("/users/{user_id}/block")
async def unblock_person(
    user_id: str,
    request: Request,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    await _limit(request, identity, "blocks")
    return await blocking.unblock_user(database, identity, user_id)


@router.get("/social/notifications")
async def notification_counts(
    identity=Depends(current_identity), database=Depends(get_database)
):
    return await notifications.unread_counts(database, identity)


@router.post("/social/notifications/read")
async def read_notifications(
    payload: SeenNotifications,
    identity=Depends(current_identity),
    database=Depends(get_database),
):
    return await notifications.mark_read(database, identity, payload)
