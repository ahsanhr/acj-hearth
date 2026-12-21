from datetime import UTC, datetime

from bson import ObjectId
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.errors import WriteError
from tests.social.test_social import board, friend, get, invite, post, preferences
from tests.support.accounts import create_account
from tests.support.auth import PASSWORD, call


def test_signup_discovery_choice_is_atomic_and_partial_search_is_literal(
    api, account, monkeypatch
):
    http, db = api
    original = AsyncCollection.insert_one

    async def fail_preferences(self, document, *args, **kwargs):
        if self.name == "social_preferences":
            raise WriteError("Injected preference write failure", code=121)
        return await original(self, document, *args, **kwargs)

    monkeypatch.setattr(AsyncCollection, "insert_one", fail_preferences)
    failed = http.post(
        "/api/v1/users",
        json={
            "email": "hidden@example.com",
            "password": PASSWORD,
            "discoverable": False,
        },
    )
    assert failed.status_code == 503
    assert call(http, db.users.count_documents, {"email": "hidden@example.com"}) == 0
    monkeypatch.setattr(AsyncCollection, "insert_one", original)
    response = http.post(
        "/api/v1/users",
        json={
            "email": "hidden@example.com",
            "password": PASSWORD,
            "discoverable": False,
        },
    )
    assert response.status_code == 201, response.text
    uid = ObjectId(response.json()["id"])
    assert (
        call(http, db.social_preferences.find_one, {"_id": uid})["discoverable"]
        is False
    )
    login = http.post(
        "/api/v1/auth/login", json={"email": "hidden@example.com", "password": PASSWORD}
    )
    hidden = {"headers": {"Authorization": "Bearer " + login.json()["access_token"]}}
    assert (
        get(http, hidden, "/users/me/social-preferences").json()["onboarding_completed"]
        is False
    )
    assert preferences(http, hidden, onboarding_completed=True)["discoverable"] is False
    other = create_account(http, db, "alexandra@example.com")
    call(
        http,
        db.users.update_one,
        {"_id": other["user"]["_id"]},
        {"$set": {"name": "Alexandra Example"}},
    )
    result = get(http, account, "/users/search?q=lexa")
    assert [row["id"] for row in result.json()["items"]] == [other["public"]["id"]]
    assert "@example.com" not in result.text
    assert get(http, account, "/users/search?q=.*").json()["items"] == []
    assert get(http, account, "/users/search?q=hidden").json()["items"] == []
    assert get(http, account, "/users/search?q=" + str(uid)).json()["items"][0][
        "id"
    ] == str(uid)


def test_blocking_stops_requests_both_directions_and_preserves_existing_boards(
    api, account
):
    http, db = api
    other = create_account(http, db, "other@example.com")
    outsider = create_account(http, db, "outsider@example.com")
    friend(http, account, other)
    shared = board(http, account)
    pending = invite(http, account, shared, other)
    assert (
        post(
            http, other, f"/board-invitations/{pending.json()['id']}/accept"
        ).status_code
        == 200
    )
    private = board(http, account)
    pending = invite(http, account, private, other)
    assert pending.status_code == 201
    target = other["public"]["id"]
    blocked = post(http, account, f"/users/{target}/block")
    assert blocked.status_code == 200, blocked.text
    assert post(http, account, f"/users/{target}/block").status_code == 200
    assert call(http, db.user_blocks.count_documents, {}) == 1
    assert (
        get(http, account, "/users/me/blocked").json()["items"][0]["person"]["id"]
        == target
    )
    assert get(http, outsider, "/users/me/blocked").json()["items"] == []
    assert get(http, account, "/friends").json()["items"] == []
    assert get(http, other, "/board-invitations").json()["items"] == []
    assert get(http, other, "/social/notifications").json()["total"] == 0
    assert get(http, other, f"/boards/{shared}").status_code == 200
    for sender, recipient in [(account, other), (other, account)]:
        assert (
            get(http, sender, "/users/search?q=" + recipient["public"]["id"]).json()[
                "items"
            ]
            == []
        )
        assert (
            post(
                http,
                sender,
                "/friends/requests",
                {"user_id": recipient["public"]["id"]},
            ).status_code
            == 403
        )
    preferences(http, other, board_invites="anyone")
    assert invite(http, account, private, other).status_code == 403
    assert (
        post(
            http, other, f"/board-invitations/{pending.json()['id']}/accept"
        ).status_code
        == 409
    )
    link = post(http, account, f"/boards/{private}/invitations")
    assert link.status_code == 201
    assert (
        post(
            http, other, "/boards/invitations/accept", {"token": link.json()["token"]}
        ).status_code
        == 403
    )
    assert get(http, other, f"/boards/{private}").status_code == 403
    assert (
        post(http, account, "/users/" + account["public"]["id"] + "/block").status_code
        == 400
    )
    assert (
        post(http, other, "/users/" + account["public"]["id"] + "/block").status_code
        == 200
    )
    assert (
        http.delete(
            "/api/v1/users/" + target + "/block", headers=account["headers"]
        ).status_code
        == 200
    )
    assert get(http, account, "/users/search?q=" + target).json()["items"] == []
    assert (
        http.delete(
            "/api/v1/users/" + account["public"]["id"] + "/block",
            headers=other["headers"],
        ).status_code
        == 200
    )
    assert get(http, account, "/friends").json()["items"] == []
    assert (
        post(http, account, "/friends/requests", {"user_id": target}).status_code == 201
    )


def test_read_receipts_are_scoped_versioned_and_do_not_accept_requests(api, account):
    http, db = api
    other = create_account(http, db, "other@example.com")
    outsider = create_account(http, db, "outsider@example.com")
    sent = post(http, account, "/friends/requests", {"user_id": other["public"]["id"]})
    rid = sent.json()["id"]
    row = get(http, other, "/friends?view=incoming").json()["items"][0]
    assert row["unread"] is True
    assert get(http, other, "/social/notifications").json() == {
        "friendRequests": 1,
        "boardInvitations": 0,
        "total": 1,
    }
    assert get(http, account, "/social/notifications").json()["total"] == 0
    payload = {
        "friend_requests": [{"id": rid, "createdAt": row["createdAt"]}],
        "board_invitations": [],
    }
    assert (
        post(http, outsider, "/social/notifications/read", payload).json()["marked"]
        == 0
    )
    bad = {
        "friend_requests": [
            {"id": rid, "createdAt": datetime(2000, 1, 1, tzinfo=UTC).isoformat()}
        ]
    }
    assert post(http, other, "/social/notifications/read", bad).json()["marked"] == 0
    assert (
        post(http, other, "/social/notifications/read", payload).json()["marked"] == 1
    )
    assert (
        post(http, other, "/social/notifications/read", payload).json()["marked"] == 0
    )
    assert get(http, other, "/social/notifications").json()["total"] == 0
    assert get(http, other, "/friends").json()["items"] == []
    assert (
        call(http, db.friendships.find_one, {"_id": ObjectId(rid)})["status"]
        == "pending"
    )
    assert post(http, account, f"/friends/requests/{rid}/cancel").status_code == 200
    resent = post(
        http, account, "/friends/requests", {"user_id": other["public"]["id"]}
    )
    assert resent.status_code == 201
    assert (
        post(http, other, "/social/notifications/read", payload).json()["marked"] == 0
    )
    assert get(http, other, "/social/notifications").json()["total"] == 1
    assert (
        post(http, other, f"/friends/requests/{resent.json()['id']}/accept").status_code
        == 200
    )
    bid = board(http, account)
    invite_row = invite(http, account, bid, other)
    assert invite_row.status_code == 201
    row = get(http, other, "/board-invitations").json()["items"][0]
    assert get(http, other, "/social/notifications").json()["boardInvitations"] == 1
    payload = {"board_invitations": [{"id": row["id"], "createdAt": row["createdAt"]}]}
    assert (
        post(http, other, "/social/notifications/read", payload).json()["marked"] == 1
    )
    assert get(http, other, "/social/notifications").json()["total"] == 0
    assert get(http, other, f"/boards/{bid}").status_code == 403
    assert (
        post(http, other, f"/board-invitations/{row['id']}/accept").status_code == 200
    )
    assert get(http, other, f"/boards/{bid}").status_code == 200


def test_block_records_are_cleaned_when_an_account_is_deleted(api, account):
    http, db = api
    other = create_account(http, db, "other@example.com")
    assert (
        post(http, account, "/users/" + other["public"]["id"] + "/block").status_code
        == 200
    )
    assert (
        post(http, other, "/users/" + account["public"]["id"] + "/block").status_code
        == 200
    )
    deleted = http.request(
        "DELETE",
        "/api/v1/users/me",
        headers=account["headers"],
        json={"current_password": PASSWORD},
    )
    assert deleted.status_code == 204, deleted.text
    assert call(http, db.user_blocks.count_documents, {}) == 0
    assert get(http, other, "/users/me/blocked").json()["items"] == []
