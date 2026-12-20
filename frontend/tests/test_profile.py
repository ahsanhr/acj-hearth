import pytest
import test_frontend
from playwright.sync_api import expect

api_state = test_frontend.api_state
frontend_page = test_frontend.frontend_page
sign_in = test_frontend.sign_in


def open_profile(page):
    sign_in(page)
    page.locator("#navbar-user-display-name").click()
    expect(page.locator("#view-account")).to_be_visible()


def save(page):
    page.locator("#account-current-password").fill("existing-password")
    page.get_by_role("button", name="Save account details").click()


def test_profile_name_edit_keeps_id_session_and_board_access(frontend_page, api_state):
    page = frontend_page
    open_profile(page)
    assert page.locator("#modal-view").evaluate("el => el.scrollTop") == 0
    expect(page.get_by_label("Your permanent user ID")).to_have_value("user-1")
    expect(page.get_by_label("Your permanent user ID")).to_have_attribute(
        "readonly", ""
    )
    page.get_by_label("Display name", exact=True).fill("Taylor")
    save(page)
    expect(page.locator("#account-status")).to_have_text("Account details saved.")
    expect(page.locator("#account-user-display-name")).to_have_text("Taylor")
    expect(page.locator("#navbar-user-display-name")).to_have_text("Taylor")
    expect(page.locator("#account-current-password")).to_have_value("")
    expect(page.get_by_label("Your permanent user ID")).to_have_value("user-1")
    body = [
        body
        for method, path, body, _ in api_state["requests"]
        if method == "PATCH" and path == "/users/me"
    ][-1]
    assert body == {"name": "Taylor", "current_password": "existing-password"}
    page.locator("#account-boards").get_by_role("button", name="Open board").click()
    expect(page.locator("#modal-view")).not_to_be_visible()
    expect(page.locator("#board-heading")).to_have_text("Family Hearth")


@pytest.mark.parametrize("change", ["email", "password"])
def test_profile_credentials_change_requires_sign_in(frontend_page, change):
    page = frontend_page
    open_profile(page)
    if change == "email":
        page.locator("#account-email").fill("new@example.com")
    else:
        page.locator("#account-new-password").fill("A new sufficiently long Password9!")
        page.locator("#account-confirm-password").fill(
            "A new sufficiently long Password9!"
        )
    save(page)
    expect(page.locator("#view-login")).to_be_visible()
    expect(page.locator("#workspace")).to_be_hidden()
    expect(page.locator("#auth-status")).to_contain_text("Account details saved.")
    expect(page.locator("#login-email")).to_have_value(
        "new@example.com" if change == "email" else "alex@example.com"
    )
    for field in ("current", "new", "confirm"):
        expect(page.locator(f"#account-{field}-password")).to_have_value("")


def test_profile_failure_keeps_edits_and_clears_passwords(frontend_page, api_state):
    page = frontend_page
    open_profile(page)
    api_state["fail_profile"] = True
    page.locator("#account-name").fill("Draft name")
    save(page)
    expect(page.locator("#auth-error")).to_have_text("Current password is incorrect.")
    expect(page.locator("#account-name")).to_have_value("Draft name")
    expect(page.locator("#account-current-password")).to_have_value("")
    expect(page.locator("#navbar-user-display-name")).to_have_text("Alex")
    api_state["fail_profile"] = False
    save(page)
    expect(page.locator("#account-status")).to_have_text("Account details saved.")


def test_profile_rejects_password_mismatch_without_write(frontend_page, api_state):
    page = frontend_page
    open_profile(page)
    page.locator("#account-new-password").fill("A new sufficiently long Password9!")
    page.locator("#account-confirm-password").fill("Another password mismatch9!")
    save(page)
    expect(page.locator("#auth-error")).to_have_text("New passwords do not match.")
    assert not any(method == "PATCH" for method, _, _, _ in api_state["requests"])
    page.locator("#btn-account-back").click()
    expect(page.locator("#account-new-password")).to_have_value("")


def test_profile_board_owner_can_rename_and_revoke_links(frontend_page, api_state):
    api_state["invitations"] = [
        {"id": "invite-1", "expiresAt": "2099-01-01T00:00:00Z", "revoked": False}
    ]
    page = frontend_page
    open_profile(page)
    row = page.locator('#account-boards > li[data-board-id="board-1"]')
    row.locator("summary").click()
    row.get_by_label("Board name", exact=True).fill("New board name")
    row.get_by_role("button", name="Save board settings").click()
    expect(row.locator("h3")).to_have_text("New board name")
    expect(page.locator("#board-heading")).to_have_text("New board name Hearth")
    row.get_by_role("button", name="Manage invitation links").click()
    expect(row.locator(".profile-invitations")).to_contain_text("Active")
    row.get_by_role("button", name="Revoke link").click()
    expect(row.locator(".profile-invitations")).to_contain_text("Revoked")
    assert api_state["invitations"][0]["revoked"] is True


def test_profile_loads_all_board_pages_with_member_roles(frontend_page, api_state):
    api_state["boards"].extend(
        {"_id": f"extra-{i:03}", "boardName": f"Shared {i}", "createdBy": "user-2"}
        for i in range(101)
    )
    page = frontend_page
    open_profile(page)
    expect(page.locator("#account-boards > li")).to_have_count(100)
    page.locator("#btn-account-load-boards").click()
    expect(page.locator("#account-boards > li")).to_have_count(102)
    expect(page.locator("#btn-account-load-boards")).to_be_hidden()
    member = page.locator('#account-boards > li[data-board-id="extra-100"]')
    expect(member).to_contain_text("Member")
    expect(member.locator("summary")).to_have_count(0)


def test_personal_invitation_preference_saves_and_survives_reopening(
    frontend_page, api_state
):
    page = frontend_page
    open_profile(page)
    preference = page.get_by_label("Allow other users to add me directly to boards")
    expect(preference).to_be_checked()
    preference.uncheck()
    page.get_by_role("button", name="Save invitation preference").click()
    expect(page.locator("#account-status")).to_have_text("Invitation preference saved.")
    assert api_state["allow_board_adds"] is False
    page.locator("#btn-account-back").click()
    page.locator("#navbar-user-display-name").click()
    expect(preference).not_to_be_checked()


def test_preference_load_failure_cannot_overwrite_saved_choice(
    frontend_page, api_state
):
    api_state["fail_preferences"] = True
    api_state["allow_board_adds"] = False
    page = frontend_page
    open_profile(page)
    expect(page.locator("#account-preferences-status")).to_contain_text(
        "could not be loaded"
    )
    expect(
        page.get_by_role("button", name="Save invitation preference")
    ).to_be_disabled()
    api_state["fail_preferences"] = False
    page.get_by_role("button", name="Retry loading preference").click()
    expect(
        page.get_by_label("Allow other users to add me directly to boards")
    ).not_to_be_checked()
    expect(
        page.get_by_role("button", name="Save invitation preference")
    ).to_be_enabled()


def test_owner_can_disable_invitation_links_from_profile(frontend_page, api_state):
    page = frontend_page
    open_profile(page)
    row = page.locator('#account-boards > li[data-board-id="board-1"]')
    row.locator("summary").click()
    allow = row.get_by_label("Allow people to join using invitation links")
    expect(allow).to_be_checked()
    allow.uncheck()
    row.get_by_role("button", name="Save board settings").click()
    expect(page.locator("#account-status")).to_have_text("Board settings saved.")
    assert api_state["boards"][0]["allowInviteLinks"] is False
    page.locator("#btn-account-back").click()
    expect(page.locator("#btn-invite")).to_be_hidden()


def test_name_edit_does_not_cancel_an_inflight_board_refresh(frontend_page, api_state):
    import json

    page = frontend_page
    sign_in(page)
    pending = []
    page.route("**/api/v1/boards/page", lambda route: pending.append(route))
    page.locator("#btn-refresh").click()
    page.locator("#navbar-user-display-name").click()
    page.locator("#account-name").fill("Updated name")
    save(page)
    expect(page.locator("#account-status")).to_have_text("Account details saved.")
    assert pending
    pending[0].fulfill(
        content_type="application/json",
        body=json.dumps(
            {
                "items": [
                    *api_state["boards"],
                    {
                        "_id": "board-2",
                        "boardName": "Newly shared",
                        "createdBy": "user-2",
                    },
                ],
                "nextCursor": None,
            }
        ),
    )
    expect(page.locator("#account-boards > li")).to_have_count(2)
    expect(page.locator("#account-user-display-name")).to_have_text("Updated name")
