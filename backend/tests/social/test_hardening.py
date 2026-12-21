"""Regression coverage for blocking, notification receipts and block races."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from bson import ObjectId
from tests.social.test_social import board, friend, get, invite, post
from tests.support.accounts import create_account
from tests.support.auth import call


def _settle(http, response, who, path, payload=None):
    """Retry only the legitimate retryable database_busy outcome."""
    if response.status_code == 503:
        assert response.json()["error"]["code"] == "database_busy"
        return post(http, who, path, payload)
    return response


def _unblock(http, who, target):
    return http.delete(f"/api/v1/users/{target}/block", headers=who["headers"])


def test_block_withdraws_pending_friend_request_and_unread_count(api, account):
    http, db = api
    other = create_account(http, db, "other@example.com")
    sent = post(http, account, "/friends/requests", {"user_id": other["public"]["id"]})
    rid = sent.json()["id"]
    row = get(http, other, "/friends?view=incoming").json()["items"][0]
    assert get(http, other, "/social/notifications").json()["total"] == 1

    # The *recipient* blocking the sender must also withdraw the request.
    assert (
        post(http, other, f"/users/{account['public']['id']}/block").status_code == 200
    )
    assert get(http, other, "/social/notifications").json()["total"] == 0
    assert get(http, other, "/friends?view=incoming").json()["items"] == []
    assert get(http, account, "/friends?view=outgoing").json()["items"] == []
    assert post(http, other, f"/friends/requests/{rid}/accept").status_code == 403
    payload = {"friend_requests": [{"id": rid, "createdAt": row["createdAt"]}]}
    assert (
        post(http, other, "/social/notifications/read", payload).json()["marked"] == 0
    )

    # Unblocking never resurrects the old request or a friendship.
    assert _unblock(http, other, account["public"]["id"]).status_code == 200
    assert post(http, other, f"/friends/requests/{rid}/accept").status_code == 409
    assert get(http, other, "/friends").json()["items"] == []
    assert get(http, account, "/friends").json()["items"] == []
    assert get(http, other, "/social/notifications").json()["total"] == 0


def test_block_cycle_does_not_reset_friend_request_decline_cooldown(api, account):
    http, db = api
    other = create_account(http, db, "other@example.com")
    mine, theirs = account["public"]["id"], other["public"]["id"]
    rid = post(http, account, "/friends/requests", {"user_id": theirs}).json()["id"]
    assert post(http, other, f"/friends/requests/{rid}/decline").status_code == 200
    before = call(http, db.friendships.find_one, {"_id": ObjectId(rid)})
    assert before["status"] == "declined"

    for blocker, target in ((account, theirs), (other, mine)):
        assert post(http, blocker, f"/users/{target}/block").status_code == 200
        assert _unblock(http, blocker, target).status_code == 200
        for sender, recipient in ((account, theirs), (other, mine)):
            retry = post(http, sender, "/friends/requests", {"user_id": recipient})
            assert retry.status_code == 429, retry.text
            assert int(retry.headers["retry-after"]) > 0
        after = call(http, db.friendships.find_one, {"_id": ObjectId(rid)})
        assert after["status"] == "declined"
        assert after["updatedAt"] == before["updatedAt"]


def test_block_target_must_exist_and_blocking_disabled_account_is_allowed(api, account):
    http, db = api
    other = create_account(http, db, "other@example.com")
    missing = post(http, account, f"/users/{ObjectId()}/block")
    assert missing.status_code == 404
    assert call(http, db.user_blocks.count_documents, {}) == 0
    call(
        http,
        db.users.update_one,
        {"_id": other["user"]["_id"]},
        {"$set": {"disabled": True}},
    )
    assert (
        post(http, account, f"/users/{other['public']['id']}/block").status_code == 200
    )
    assert call(http, db.user_blocks.count_documents, {}) == 1
    # The block stays listed so the blocker can still undo it.
    listed = get(http, account, "/users/me/blocked").json()["items"]
    assert [row["person"]["id"] for row in listed] == [other["public"]["id"]]


def test_search_hides_blocked_and_disabled_people_but_not_from_bystanders(api, account):
    http, db = api
    names = {}
    people = {}
    for label in ("blocked", "bystander", "disabled"):
        people[label] = create_account(http, db, f"{label}@example.com")
        names[label] = f"Zephyr {label.title()}"
        call(
            http,
            db.users.update_one,
            {"_id": people[label]["user"]["_id"]},
            {"$set": {"name": names[label]}},
        )
    call(
        http,
        db.users.update_one,
        {"_id": people["disabled"]["user"]["_id"]},
        {"$set": {"disabled": True}},
    )
    assert (
        post(
            http, account, f"/users/{people['blocked']['public']['id']}/block"
        ).status_code
        == 200
    )
    found = get(http, account, "/users/search?q=ZEPHYR").json()["items"]
    assert [row["id"] for row in found] == [people["bystander"]["public"]["id"]]
    # Blocking is symmetric: the blocked side cannot find the blocker either.
    call(
        http,
        db.users.update_one,
        {"_id": account["user"]["_id"]},
        {"$set": {"name": "Zephyr Warden"}},
    )
    seen = get(http, people["blocked"], "/users/search?q=zephyr").json()["items"]
    assert account["public"]["id"] not in [row["id"] for row in seen]
    assert (
        get(http, people["bystander"], "/users/search?q=zephyr warden").json()["items"][
            0
        ]["id"]
        == account["public"]["id"]
    )
    # A bystander is unaffected and a disabled account is not found by ID either.
    bystander = get(http, people["bystander"], "/users/search?q=ZEPHYR").json()["items"]
    assert people["blocked"]["public"]["id"] in [row["id"] for row in bystander]
    by_id = get(http, account, "/users/search?q=" + people["disabled"]["public"]["id"])
    assert by_id.json()["items"] == []


def test_board_invitation_read_receipt_is_recipient_scoped_and_versioned(api, account):
    http, db = api
    other = create_account(http, db, "other@example.com")
    outsider = create_account(http, db, "outsider@example.com")
    friend(http, account, other)
    bid = board(http, account)
    rid = invite(http, account, bid, other).json()["id"]
    row = get(http, other, "/board-invitations").json()["items"][0]
    payload = {"board_invitations": [{"id": rid, "createdAt": row["createdAt"]}]}
    # Neither a third party nor the sender can mark the recipient's item read.
    for who in (outsider, account):
        assert (
            post(http, who, "/social/notifications/read", payload).json()["marked"] == 0
        )
    assert get(http, other, "/social/notifications").json()["boardInvitations"] == 1
    # A friend-request list in the same call must not satisfy an invitation id.
    cross = {"friend_requests": payload["board_invitations"]}
    assert post(http, other, "/social/notifications/read", cross).json()["marked"] == 0
    assert get(http, other, "/social/notifications").json()["boardInvitations"] == 1

    # Re-sending after a decline creates a new version of the same document.
    assert post(http, other, f"/board-invitations/{rid}/decline").status_code == 200
    call(
        http,
        db.direct_board_invitations.update_one,
        {"_id": ObjectId(rid)},
        {"$set": {"updatedAt": row_time(-2)}},
    )
    assert invite(http, account, bid, other).json()["id"] == rid
    assert get(http, other, "/social/notifications").json()["boardInvitations"] == 1
    assert (
        post(http, other, "/social/notifications/read", payload).json()["marked"] == 0
    )
    assert get(http, other, "/social/notifications").json()["boardInvitations"] == 1
    fresh = get(http, other, "/board-invitations").json()["items"][0]
    assert fresh["unread"] is True
    payload["board_invitations"][0]["createdAt"] = fresh["createdAt"]
    assert (
        post(http, other, "/social/notifications/read", payload).json()["marked"] == 1
    )
    assert get(http, other, "/board-invitations").json()["items"][0]["unread"] is False
    assert get(http, other, f"/boards/{bid}").status_code == 403


def row_time(days):
    from app.core.security import utcnow

    return utcnow() + timedelta(days=days)


def test_notification_counts_ignore_expired_and_disabled_senders(api, account):
    http, db = api
    other = create_account(http, db, "other@example.com")
    rid = post(
        http, account, "/friends/requests", {"user_id": other["public"]["id"]}
    ).json()["id"]
    assert get(http, other, "/social/notifications").json()["total"] == 1
    disabled = {"_id": account["user"]["_id"]}
    call(http, db.users.update_one, disabled, {"$set": {"disabled": True}})
    assert get(http, other, "/social/notifications").json()["total"] == 0
    call(http, db.users.update_one, disabled, {"$set": {"disabled": False}})
    assert get(http, other, "/social/notifications").json()["total"] == 1
    call(
        http,
        db.friendships.update_one,
        {"_id": ObjectId(rid)},
        {"$set": {"expiresAt": row_time(-1)}},
    )
    assert get(http, other, "/social/notifications").json()["total"] == 0
    # The sender's own outgoing request never counts toward their badge.
    assert get(http, account, "/social/notifications").json()["total"] == 0


def test_concurrent_block_and_invitation_accept_never_leave_pending_contact(
    api, account
):
    http, db = api
    other = create_account(http, db, "other@example.com")
    friend(http, account, other)
    bid = board(http, account)
    rid = invite(http, account, bid, other).json()["id"]
    accept_path = f"/board-invitations/{rid}/accept"
    block_path = f"/users/{other['public']['id']}/block"
    with ThreadPoolExecutor(max_workers=2) as pool:
        accept = pool.submit(post, http, other, accept_path)
        block = pool.submit(post, http, account, block_path)
        accept, block = accept.result(), block.result()
    accept = _settle(http, accept, other, accept_path)
    block = _settle(http, block, account, block_path)
    assert block.status_code == 200
    assert accept.status_code in (200, 403, 409)
    stored = call(http, db.boards.find_one, {"_id": ObjectId(bid)})
    # Membership exists exactly when the accept won; it is never half-applied.
    assert (other["user"]["_id"] in stored["members"]) == (accept.status_code == 200)
    assert stored["members"].count(other["user"]["_id"]) <= 1
    assert call(http, db.user_blocks.count_documents, {}) == 1
    assert (
        call(http, db.direct_board_invitations.count_documents, {"status": "pending"})
        == 0
    )
    assert call(http, db.friendships.count_documents, {"status": "accepted"}) == 0


def test_concurrent_block_and_friend_request_never_leave_pending_request(api, account):
    http, db = api
    other = create_account(http, db, "other@example.com")
    request = {"user_id": other["public"]["id"]}
    block_path = f"/users/{account['public']['id']}/block"
    with ThreadPoolExecutor(max_workers=2) as pool:
        sent = pool.submit(post, http, account, "/friends/requests", request)
        block = pool.submit(post, http, other, block_path)
        sent, block = sent.result(), block.result()
    sent = _settle(http, sent, account, "/friends/requests", request)
    block = _settle(http, block, other, block_path)
    assert block.status_code == 200
    assert sent.status_code in (201, 403)
    assert call(http, db.friendships.count_documents, {"status": "pending"}) == 0
    assert get(http, other, "/social/notifications").json()["total"] == 0
    assert get(http, other, "/friends?view=incoming").json()["items"] == []
