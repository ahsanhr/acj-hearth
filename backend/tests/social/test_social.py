from bson import ObjectId
from tests.support.accounts import create_account, seed_name
from tests.support.auth import PASSWORD, call


def post(http, account, path, payload=None):
    return http.post("/api/v1" + path, headers=account["headers"], json=payload)


def get(http, account, path):
    return http.get("/api/v1" + path, headers=account["headers"])


def preferences(http, account, **fields):
    response = http.patch(
        "/api/v1/users/me/social-preferences", headers=account["headers"], json=fields
    )
    assert response.status_code == 200, response.text
    return response.json()


def friend(http, sender, recipient):
    response = post(
        http, sender, "/friends/requests", {"user_id": recipient["public"]["id"]}
    )
    assert response.status_code == 201, response.text
    accepted = post(
        http, recipient, f"/friends/requests/{response.json()['id']}/accept"
    )
    assert accepted.status_code == 200, accepted.text
    return response.json()["id"]


def board(http, owner):
    response = post(
        http,
        owner,
        "/boards/",
        {
            "boardName": "Private social board",
            "createdBy": owner["public"]["id"],
            "members": [],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["_id"]


def invite(http, owner, bid, recipient):
    return post(
        http,
        owner,
        f"/boards/{bid}/direct-invitations",
        {"user_id": recipient["public"]["id"]},
    )


def test_search_disambiguates_ids_hides_email_and_respects_discovery(api, account):
    http, db = api
    other = create_account(http, db, "other@example.com")
    hidden = create_account(http, db, "hidden@example.com")
    for person in (other, hidden):
        seed_name(http, db, person, "Same Name")
    result = get(http, account, "/users/search?q=same%20name")
    assert result.status_code == 200, result.text
    assert {row["id"] for row in result.json()["items"]} == {
        other["public"]["id"],
        hidden["public"]["id"],
    }
    assert all(
        set(row) == {"id", "name", "relationship"} for row in result.json()["items"]
    )
    assert "@example.com" not in result.text
    preferences(http, hidden, discoverable=False)
    result = get(http, account, "/users/search?q=Same%20Name")
    assert [row["id"] for row in result.json()["items"]] == [other["public"]["id"]]
    assert (
        get(http, account, "/users/search?q=" + hidden["public"]["id"]).json()["items"][
            0
        ]["id"]
        == hidden["public"]["id"]
    )
    assert (
        get(http, account, "/users/search?q=" + account["public"]["id"]).json()["items"]
        == []
    )
    assert http.get("/api/v1/users/search?q=Same%20Name").status_code == 401
    assert get(http, account, "/users/search?q=x").status_code == 422
    assert (
        get(http, account, "/users/search?q=Same%20Name&cursor=invalid").status_code
        == 400
    )
    defaults = get(http, other, "/users/me/social-preferences").json()
    assert defaults == {
        "discoverable": True,
        "allow_friend_requests": True,
        "board_invites": "friends",
        "onboarding_completed": False,
    }
    assert (
        http.patch(
            "/api/v1/users/me/social-preferences",
            headers=other["headers"],
            json={"discoverable": 0},
        ).status_code
        == 422
    )
    preferences(http, other, board_invites="nobody")
    assert preferences(http, other, discoverable=False)["board_invites"] == "nobody"


def test_mutual_friend_requests_deduplicate_and_require_recipient_consent(api, account):
    http, db = api
    other = create_account(http, db, "other@example.com")
    outsider = create_account(http, db, "outsider@example.com")
    assert (
        post(
            http, account, "/friends/requests", {"user_id": account["public"]["id"]}
        ).status_code
        == 400
    )
    response = post(
        http, account, "/friends/requests", {"user_id": other["public"]["id"]}
    )
    assert response.status_code == 201, response.text
    rid = response.json()["id"]
    assert (
        post(
            http, account, "/friends/requests", {"user_id": other["public"]["id"]}
        ).json()["id"]
        == rid
    )
    assert (
        post(
            http, other, "/friends/requests", {"user_id": account["public"]["id"]}
        ).status_code
        == 409
    )
    assert get(http, account, "/friends").json()["items"] == []
    assert (
        get(http, other, "/friends?view=incoming").json()["items"][0]["person"]["id"]
        == account["public"]["id"]
    )
    assert post(http, outsider, f"/friends/requests/{rid}/accept").status_code == 404
    assert post(http, account, f"/friends/requests/{rid}/accept").status_code == 403
    assert post(http, other, f"/friends/requests/{rid}/accept").status_code == 200
    assert (
        get(http, account, "/friends").json()["items"][0]["person"]["id"]
        == other["public"]["id"]
    )
    stored = call(http, db.friendships.find_one, {"_id": ObjectId(rid)})
    assert stored["status"] == "accepted" and "expiresAt" not in stored
    removed = http.delete(
        "/api/v1/friends/" + other["public"]["id"], headers=account["headers"]
    )
    assert removed.status_code == 200
    response = post(
        http, account, "/friends/requests", {"user_id": other["public"]["id"]}
    )
    assert (
        post(
            http, other, f"/friends/requests/{response.json()['id']}/decline"
        ).status_code
        == 200
    )
    retry = post(http, account, "/friends/requests", {"user_id": other["public"]["id"]})
    assert retry.status_code == 429 and int(retry.headers["retry-after"]) > 0
    preferences(http, outsider, allow_friend_requests=False)
    assert (
        post(
            http, account, "/friends/requests", {"user_id": outsider["public"]["id"]}
        ).status_code
        == 403
    )
    preferences(http, outsider, allow_friend_requests=True)
    pending = post(
        http, account, "/friends/requests", {"user_id": outsider["public"]["id"]}
    )
    assert (
        post(
            http, account, f"/friends/requests/{pending.json()['id']}/cancel"
        ).status_code
        == 200
    )
    assert get(http, outsider, "/friends?view=incoming").json()["items"] == []


def test_direct_board_invites_respect_owner_friendship_privacy_and_acceptance(
    api, account
):
    http, db = api
    other = create_account(http, db, "other@example.com")
    outsider = create_account(http, db, "outsider@example.com")
    bid = board(http, account)
    assert invite(http, account, bid, other).status_code == 403
    friend(http, account, other)
    response = invite(http, account, bid, other)
    assert response.status_code == 201, response.text
    rid = response.json()["id"]
    assert invite(http, account, bid, other).json()["id"] == rid
    assert get(http, other, f"/boards/{bid}").status_code == 403
    assert (
        get(http, other, "/board-invitations").json()["items"][0]["boardName"]
        == "Private social board"
    )
    assert get(http, outsider, "/board-invitations").json()["items"] == []
    assert post(http, outsider, f"/board-invitations/{rid}/accept").status_code == 404
    assert post(http, account, f"/board-invitations/{rid}/accept").status_code == 404
    preferences(http, other, board_invites="nobody")
    assert post(http, other, f"/board-invitations/{rid}/accept").status_code == 403
    assert get(http, other, f"/boards/{bid}").status_code == 403
    preferences(http, other, board_invites="friends")
    assert post(http, other, f"/board-invitations/{rid}/accept").status_code == 200
    assert get(http, other, f"/boards/{bid}").status_code == 200
    assert post(http, other, f"/board-invitations/{rid}/accept").status_code == 409
    assert invite(http, other, bid, outsider).status_code == 403
    second = board(http, account)
    pending = invite(http, account, second, other)
    assert pending.status_code == 201
    assert (
        http.delete(
            "/api/v1/friends/" + other["public"]["id"], headers=account["headers"]
        ).status_code
        == 200
    )
    assert get(http, other, f"/boards/{bid}").status_code == 200
    assert get(http, other, "/board-invitations").json()["items"] == []
    assert (
        post(
            http, other, f"/board-invitations/{pending.json()['id']}/accept"
        ).status_code
        == 409
    )
    preferences(http, outsider, board_invites="anyone")
    sent = invite(http, account, second, outsider)
    assert sent.status_code == 201
    assert (
        post(
            http, outsider, f"/board-invitations/{sent.json()['id']}/decline"
        ).status_code
        == 200
    )
    assert invite(http, account, second, outsider).status_code == 429
    friend(http, account, other)
    call(
        http,
        db.users.update_one,
        {"_id": other["user"]["_id"]},
        {"$set": {"disabled": True}},
    )
    assert (
        http.delete(
            "/api/v1/friends/" + other["public"]["id"], headers=account["headers"]
        ).status_code
        == 200
    )
    assert get(http, account, "/friends").json()["items"] == []


def test_account_delete_cleans_social_links_without_deleting_other_accounts(
    api, account
):
    http, db = api
    other = create_account(http, db, "other@example.com")
    friend(http, account, other)
    own, shared = board(http, account), board(http, other)
    assert invite(http, account, own, other).status_code == 201
    assert invite(http, other, shared, account).status_code == 201
    deleted = http.request(
        "DELETE",
        "/api/v1/users/me",
        headers=account["headers"],
        json={"current_password": PASSWORD},
    )
    assert deleted.status_code == 204, deleted.text
    assert call(http, db.friendships.count_documents, {}) == 0
    assert call(http, db.direct_board_invitations.count_documents, {}) == 0
    assert get(http, other, f"/boards/{shared}").status_code == 200
    assert get(http, other, "/users/me").status_code == 200


def test_search_and_friend_lists_page_without_exposing_private_account_fields(
    api, account
):
    from app.core.name_search import search_fields
    from app.core.security import utcnow

    http, db = api
    people = []
    relationships = []
    actor = account["user"]["_id"]
    for index in range(25):
        uid = ObjectId()
        person = {
            **account["user"],
            "_id": uid,
            "name": "Repeated Name",
            "email": f"page{index}@example.com",
        }
        people.append(person)
        left, right = sorted((actor, uid))
        relationships.append(
            {
                "leftID": left,
                "rightID": right,
                "requestedBy": actor,
                "status": "accepted",
                "createdAt": utcnow(),
                "updatedAt": utcnow(),
            }
        )
    call(http, db.users.insert_many, people)
    call(
        http,
        db.user_search.insert_many,
        [{"_id": row["_id"], **search_fields("Repeated Name")} for row in people],
    )
    call(http, db.friendships.insert_many, relationships)
    for route in ["/users/search?q=Repeated%20Name", "/friends?view=friends"]:
        first = get(http, account, route).json()
        assert len(first["items"]) == 20 and first["nextCursor"]
        second = get(http, account, route + "&cursor=" + first["nextCursor"]).json()
        assert len(second["items"]) == 5 and second["nextCursor"] is None
        ids = [item["id"] for item in first["items"] + second["items"]]
        assert len(set(ids)) == 25
        assert "@example.com" not in str(first) + str(second)
    info = call(http, db.friendships.index_information)
    assert any(
        index.get("unique") and index["key"] == [("leftID", 1), ("rightID", 1)]
        for index in info.values()
    )


def test_concurrent_duplicate_requests_and_acceptances_preserve_one_relationship(
    api, account
):
    from concurrent.futures import ThreadPoolExecutor

    http, db = api
    other = create_account(http, db, "other@example.com")

    def finish_busy(responses, who, path, payload=None):
        completed = []
        for response in responses:
            if response.status_code == 503:
                assert response.json()["error"]["code"] == "database_busy"
                response = post(http, who, path, payload)
            completed.append(response)
        return completed

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                post,
                http,
                account,
                "/friends/requests",
                {"user_id": other["public"]["id"]},
            )
            for _ in range(2)
        ]
        responses = [future.result() for future in futures]
    responses = finish_busy(
        responses, account, "/friends/requests", {"user_id": other["public"]["id"]}
    )
    assert [response.status_code for response in responses] == [201, 201]
    assert len({response.json()["id"] for response in responses}) == 1
    rid = responses[0].json()["id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(post, http, other, f"/friends/requests/{rid}/accept")
            for _ in range(2)
        ]
        responses = [future.result() for future in futures]
    responses = finish_busy(responses, other, f"/friends/requests/{rid}/accept")
    assert sorted(response.status_code for response in responses) == [200, 409]
    assert call(http, db.friendships.count_documents, {"status": "accepted"}) == 1
    bid = board(http, account)
    pending = invite(http, account, bid, other)
    assert pending.status_code == 201
    rid = pending.json()["id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(post, http, other, f"/board-invitations/{rid}/accept")
            for _ in range(2)
        ]
        responses = [future.result() for future in futures]
    responses = finish_busy(responses, other, f"/board-invitations/{rid}/accept")
    assert sorted(response.status_code for response in responses) == [200, 409]
    stored = call(http, db.boards.find_one, {"_id": ObjectId(bid)})
    assert stored["members"].count(other["user"]["_id"]) == 1


def test_expired_requests_are_rejected_immediately_and_decline_keeps_full_cooldown(
    api, account
):
    from datetime import timedelta

    from app.core.security import utcnow

    http, db = api
    other = create_account(http, db, "other@example.com")
    request = post(
        http, account, "/friends/requests", {"user_id": other["public"]["id"]}
    )
    rid = request.json()["id"]
    call(
        http,
        db.friendships.update_one,
        {"_id": ObjectId(rid)},
        {"$set": {"expiresAt": utcnow() - timedelta(seconds=1)}},
    )
    assert get(http, other, "/friends?view=incoming").json()["items"] == []
    assert post(http, other, f"/friends/requests/{rid}/accept").status_code in (
        404,
        409,
    )
    fresh = post(http, account, "/friends/requests", {"user_id": other["public"]["id"]})
    assert fresh.status_code == 201
    assert (
        post(http, other, f"/friends/requests/{fresh.json()['id']}/accept").status_code
        == 200
    )
    bid = board(http, account)
    request = invite(http, account, bid, other)
    rid = request.json()["id"]
    call(
        http,
        db.direct_board_invitations.update_one,
        {"_id": ObjectId(rid)},
        {"$set": {"expiresAt": utcnow() - timedelta(seconds=1)}},
    )
    assert get(http, other, "/board-invitations").json()["items"] == []
    assert post(http, other, f"/board-invitations/{rid}/accept").status_code in (
        404,
        409,
    )
    assert get(http, other, f"/boards/{bid}").status_code == 403
    fresh = invite(http, account, bid, other)
    assert fresh.status_code == 201
    rid = fresh.json()["id"]
    call(
        http,
        db.direct_board_invitations.update_one,
        {"_id": ObjectId(rid)},
        {"$set": {"expiresAt": utcnow() + timedelta(minutes=5)}},
    )
    assert post(http, other, f"/board-invitations/{rid}/decline").status_code == 200
    stored = call(http, db.direct_board_invitations.find_one, {"_id": ObjectId(rid)})
    assert stored["expiresAt"] > utcnow() + timedelta(hours=23)
    assert invite(http, account, bid, other).status_code == 429
