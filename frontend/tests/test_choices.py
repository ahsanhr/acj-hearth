import json

import test_frontend
from playwright.sync_api import expect

api_state = test_frontend.api_state
frontend_page = test_frontend.frontend_page


def signup(page, *, discoverable=True):
    page.locator("#btn-goto-signup").click()
    expect(page.locator("#view-signup")).to_contain_text(
        "Name discovery is enabled by default"
    )
    expect(page.locator("#signup-discoverable")).to_be_checked()
    page.locator("#signup-name").fill("New Person")
    page.locator("#signup-email").fill("new@example.com")
    page.locator("#signup-password").fill("A sufficiently long Password9!")
    if not discoverable:
        page.locator("#signup-discoverable").uncheck()
    page.locator("#form-signup button[type=submit]").click()
    expect(page.locator("#view-onboarding")).to_be_visible()


def test_signup_opt_out_is_preserved_in_onboarding_and_profile(
    frontend_page, api_state
):
    page = frontend_page
    signup(page, discoverable=False)
    expect(page.locator("#workspace")).to_be_hidden()
    expect(page.locator("#onboarding-discoverable")).not_to_be_checked()
    expect(page.locator("#view-onboarding")).to_contain_text("Your email is private.")
    expect(page.locator("#onboarding-board-policy")).to_have_value("friends")
    page.locator("#onboarding-board-policy").select_option("nobody")
    page.get_by_role("button", name="Save and continue").click()
    expect(page.locator("#workspace")).to_be_visible()
    assert api_state["social_preferences"]["discoverable"] is False
    assert api_state["social_preferences"]["onboarding_completed"] is True
    page.locator("#navbar-user-display-name").click()
    expect(page.get_by_label("Let people find me by display name")).not_to_be_checked()
    expect(
        page.locator("#social-panel").get_by_label("Who can send me board invitations?")
    ).to_have_value("nobody")
    expect(page.locator("#account-allow-board-adds")).to_have_count(0)


def test_onboarding_save_failure_preserves_choices_and_hides_workspace(frontend_page):
    page = frontend_page
    signup(page)
    page.locator("#onboarding-discoverable").uncheck()
    page.locator("#onboarding-board-policy").select_option("anyone")

    def fail(route):
        if route.request.method == "PATCH":
            route.fulfill(
                status=503,
                content_type="application/json",
                body=json.dumps({"error": {"message": "Try saving again."}}),
            )
        else:
            route.fallback()

    page.route("**/api/v1/users/me/social-preferences", fail)
    page.get_by_role("button", name="Save and continue").click()
    expect(page.locator("#onboarding-status")).to_have_text("Try saving again.")
    expect(page.locator("#workspace")).to_be_hidden()
    expect(page.locator("#onboarding-discoverable")).not_to_be_checked()
    expect(page.locator("#onboarding-board-policy")).to_have_value("anyone")
    page.unroute("**/api/v1/users/me/social-preferences", fail)
    page.get_by_role("button", name="Save and continue").click()
    expect(page.locator("#workspace")).to_be_visible()


def test_partial_name_search_and_block_unblock_preserve_shared_boards(
    frontend_page, api_state
):
    api_state["social_people"] = [{"id": "user-2", "name": "Alexandra"}]
    api_state["friendships"] = [
        {
            "id": "friend-1",
            "senderID": "user-2",
            "recipientID": "user-1",
            "status": "accepted",
        }
    ]
    page = frontend_page
    test_frontend.sign_in(page)
    page.locator("#navbar-user-display-name").click()
    panel = page.locator("#social-panel")
    panel.get_by_label("Find people by name or user ID", exact=True).fill("lexa")
    panel.get_by_role("button", name="Search people", exact=True).click()
    expect(panel.locator(".people-search-results")).to_contain_text("Alexandra")
    page.on("dialog", lambda dialog: dialog.accept())
    page.locator("#friends-list").get_by_role("button", name="Block user").click()
    expect(page.locator("#blocked-users")).to_contain_text("Alexandra")
    expect(page.locator("#friends-list > li")).to_have_count(0)
    expect(page.locator("#account-boards")).to_contain_text("Family")
    panel.get_by_role("button", name="Search people", exact=True).click()
    expect(panel.locator(".people-search-results > li")).to_have_count(0)
    page.locator("#blocked-users").get_by_role("button", name="Unblock user").click()
    expect(page.locator("#blocked-users > li")).to_have_count(0)
    expect(page.locator("#friends-list > li")).to_have_count(0)
    panel.get_by_role("button", name="Search people", exact=True).click()
    expect(panel.get_by_role("button", name="Add friend")).to_be_visible()


def test_unread_badge_auto_updates_and_viewing_does_not_accept(
    frontend_page, api_state
):
    page = frontend_page
    page.clock.install()
    test_frontend.sign_in(page)
    api_state["social_people"] = [{"id": "user-2", "name": "Blair"}]
    api_state["friendships"] = [
        {
            "id": "friend-1",
            "senderID": "user-2",
            "recipientID": "user-1",
            "status": "pending",
        }
    ]
    page.clock.run_for(11000)
    expect(page.locator("#notification-count")).to_have_text("1")
    page.get_by_role("button", name="Notifications, 1 unread", exact=True).click()
    row = page.locator("#friend-requests > li")
    expect(row).to_contain_text("Blair")
    row.scroll_into_view_if_needed()
    page.clock.run_for(1000)
    expect(page.locator("#notification-count")).to_be_hidden()
    assert api_state["friendships"][0]["status"] == "pending"
    assert api_state["friendships"][0].get("readAt")
    expect(page.locator("#friends-list > li")).to_have_count(0)
    page.locator("#account-name").fill("Draft name")
    api_state["social_people"].append({"id": "user-3", "name": "Casey"})
    api_state["friendships"].append(
        {
            "id": "friend-2",
            "senderID": "user-3",
            "recipientID": "user-1",
            "status": "pending",
        }
    )
    page.clock.run_for(11000)
    expect(page.locator("#friend-requests")).to_contain_text("Casey")
    expect(page.locator("#account-name")).to_have_value("Draft name")


def test_polling_pauses_when_hidden_and_late_responses_cannot_restore_logout(
    frontend_page, api_state
):
    page = frontend_page
    page.clock.install()
    test_frontend.sign_in(page)
    page.evaluate(
        "Object.defineProperty(document, 'hidden', {value: true, configurable: true}); "
        "document.dispatchEvent(new Event('visibilitychange'))"
    )
    before = sum(
        path == "/social/notifications" for _, path, _, _ in api_state["requests"]
    )
    page.clock.run_for(31000)
    assert (
        sum(path == "/social/notifications" for _, path, _, _ in api_state["requests"])
        == before
    )
    page.evaluate(
        "Object.defineProperty(document, 'hidden', {value: false, configurable: true})"
    )
    pending = []
    page.route("**/api/v1/social/notifications", lambda route: pending.append(route))
    with page.expect_request("**/api/v1/social/notifications"):
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.locator("#btn-logout").click()
    expect(page.locator("#view-login")).to_be_visible()
    assert pending
    pending[0].fulfill(
        content_type="application/json",
        body=json.dumps({"friendRequests": 99, "boardInvitations": 0, "total": 99}),
    )
    page.clock.run_for(20000)
    expect(page.locator("#notification-count")).to_be_hidden()
    expect(page.locator("#notification-count")).to_have_text("")
    expect(page.locator("#workspace")).to_be_hidden()


def test_background_unauthorized_response_does_not_override_credential_save(
    frontend_page, api_state
):
    page = frontend_page
    page.clock.install()
    test_frontend.sign_in(page)
    page.locator("#navbar-user-display-name").click()
    page.locator("#account-email").fill("changed@example.com")
    page.locator("#account-current-password").fill("existing-password")
    notifications = []
    patches = []
    page.route(
        "**/api/v1/social/notifications", lambda route: notifications.append(route)
    )

    def hold_patch(route):
        if route.request.method == "PATCH":
            patches.append(route)
            page.evaluate("window.accountPatchHeld = true")
        else:
            route.fallback()

    page.route("**/api/v1/users/me", hold_patch)
    page.clock.run_for(11000)
    page.get_by_role("button", name="Save account details").click()
    page.wait_for_function("window.accountPatchHeld === true")
    assert patches and notifications
    notifications[0].fulfill(
        status=401,
        content_type="application/json",
        body=json.dumps({"error": {"message": "Authentication required."}}),
    )
    api_state["user"]["email"] = "changed@example.com"
    api_state["restored"] = False
    patches[0].fulfill(
        content_type="application/json", body=json.dumps(api_state["user"])
    )
    expect(page.locator("#view-login")).to_be_visible()
    expect(page.locator("#login-email")).to_have_value("changed@example.com")
    expect(page.locator("#auth-status")).to_contain_text("Account details saved.")
    expect(page.locator("#workspace")).to_be_hidden()


def test_mobile_signup_and_onboarding_remain_scrollable(frontend_page):
    page = frontend_page
    page.set_viewport_size({"width": 390, "height": 844})
    signup(page, discoverable=False)
    assert page.locator("#modal-view").evaluate(
        "el => el.scrollWidth <= el.clientWidth"
    )
    page.get_by_role("button", name="Save and continue").click()
    expect(page.locator("#workspace")).to_be_visible()
    page.locator("#navbar-user-display-name").click()
    expect(page.locator("#account-user-id")).to_have_value("user-1")
    assert page.locator("#modal-view").evaluate(
        "el => el.scrollWidth <= el.clientWidth"
    )
