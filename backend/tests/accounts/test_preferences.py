"""Account privacy and owner-only invitation settings use stable account IDs."""

import pytest
from app.schemas.board import BoardUpdate
from app.schemas.social import SocialPreferences
from app.schemas.user import AccountPatch
from bson import ObjectId
from pydantic import ValidationError

from tests.support.accounts import create_account
from tests.support.auth import PASSWORD, call


@pytest.mark.parametrize("value", [None, "false", 0, 1])
def test_preferences_require_a_real_boolean(value):
    with pytest.raises(ValidationError):
        SocialPreferences(discoverable=value)
    with pytest.raises(ValidationError):
        BoardUpdate(allowInviteLinks=value)


@pytest.mark.parametrize("field", ["id", "_id", "createdBy"])
def test_account_identity_is_not_editable(field):
    with pytest.raises(ValidationError):
        AccountPatch.model_validate(
            {"current_password": PASSWORD, "name": "New name", field: str(ObjectId())}
        )
    with pytest.raises(ValidationError):
        SocialPreferences.model_validate(
            {"discoverable": False, field: str(ObjectId())}
        )


def make_board(http, owner, members=()):
    response = http.post(
        "/api/v1/boards/",
        headers=owner["headers"],
        json={
            "boardName": "Private board",
            "createdBy": owner["public"]["id"],
            "members": list(members),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["_id"]


def test_new_board_members_must_accept_even_with_an_old_opt_in(api, account):
    http, db = api
    member = create_account(http, db, "member@example.com")
    uid = member["public"]["id"]
    target = make_board(http, account)
    call(
        http,
        db.user_preferences.insert_one,
        {"_id": member["user"]["_id"], "allow_board_adds": True},
    )
    for method, route, fields in [
        (
            "POST",
            "/api/v1/boards/",
            {
                "boardName": "Blocked",
                "createdBy": account["public"]["id"],
                "members": [uid],
            },
        ),
        ("PATCH", f"/api/v1/boards/{target}", {"members": [uid]}),
    ]:
        response = http.request(method, route, headers=account["headers"], json=fields)
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "invitation_required"
    assert call(http, db.boards.count_documents, {}) == 1
    invitation = http.post(
        f"/api/v1/boards/{target}/invitations", headers=account["headers"]
    )
    assert invitation.status_code == 201
    joined = http.post(
        "/api/v1/boards/invitations/accept",
        headers=member["headers"],
        json={"token": invitation.json()["token"]},
    )
    assert joined.status_code == 200, joined.text
    assert (
        http.patch(
            f"/api/v1/boards/{target}",
            headers=account["headers"],
            json={"members": [uid], "boardName": "Still shared"},
        ).status_code
        == 200
    )
    assert (
        http.get(f"/api/v1/boards/{target}", headers=member["headers"]).status_code
        == 200
    )


def test_only_owner_controls_links_and_disabling_permanently_revokes_existing_links(
    api, account
):
    http, db = api
    member = create_account(http, db, "member@example.com")
    outsider = create_account(http, db, "outsider@example.com")
    board_id = make_board(http, account)
    call(
        http,
        db.boards.update_one,
        {"_id": ObjectId(board_id)},
        {"$addToSet": {"members": member["user"]["_id"]}},
    )
    board = f"/api/v1/boards/{board_id}"
    link = http.post(board + "/invitations", headers=account["headers"])
    assert link.status_code == 201
    assert http.get(board + "/settings", headers=account["headers"]).json() == {
        "allowInviteLinks": True
    }
    assert http.get(board + "/settings", headers=member["headers"]).status_code == 403
    denied = http.patch(
        board, headers=member["headers"], json={"allowInviteLinks": False}
    )
    assert denied.status_code == 403
    assert call(http, db.board_preferences.count_documents, {}) == 0
    changed = http.patch(
        board,
        headers=account["headers"],
        json={"boardName": " Renamed ", "allowInviteLinks": False},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["boardName"] == "Renamed"
    assert http.get(board + "/settings", headers=account["headers"]).json() == {
        "allowInviteLinks": False
    }
    assert (
        http.post(board + "/invitations", headers=account["headers"]).status_code == 403
    )

    def accept(token):
        return http.post(
            "/api/v1/boards/invitations/accept",
            headers=outsider["headers"],
            json={"token": token},
        )

    assert accept(link.json()["token"]).status_code == 404
    # Even an unrevoked record inserted after disabling cannot bypass the setting.
    call(
        http,
        db.board_invitations.update_one,
        {"_id": ObjectId(link.json()["id"])},
        {"$set": {"revoked": False}},
    )
    assert accept(link.json()["token"]).status_code == 403
    stored = call(http, db.boards.find_one, {"_id": ObjectId(board_id)})
    assert outsider["user"]["_id"] not in stored["members"]
    assert member["user"]["_id"] in stored["members"]
    call(
        http,
        db.board_invitations.update_one,
        {"_id": ObjectId(link.json()["id"])},
        {"$set": {"revoked": True}},
    )
    assert (
        http.patch(
            board, headers=account["headers"], json={"allowInviteLinks": True}
        ).status_code
        == 200
    )
    assert accept(link.json()["token"]).status_code == 404
    fresh = http.post(board + "/invitations", headers=account["headers"])
    assert fresh.status_code == 201
    assert accept(fresh.json()["token"]).status_code == 200
    # Account deletion cleans up preferences using the same immutable IDs.
    deleted = http.request(
        "DELETE",
        "/api/v1/users/me",
        headers=account["headers"],
        json={"current_password": PASSWORD},
    )
    assert deleted.status_code == 204, deleted.text
    assert (
        call(http, db.user_preferences.find_one, {"_id": account["user"]["_id"]})
        is None
    )
    assert (
        call(http, db.board_preferences.find_one, {"_id": ObjectId(board_id)}) is None
    )
