import json

import pytest
import test_frontend
from playwright.sync_api import expect

api_state = test_frontend.api_state
frontend_page = test_frontend.frontend_page


def open_profile(page):
    test_frontend.sign_in(page)
    page.locator("#navbar-user-display-name").click()
    expect(page.locator("#social-panel")).to_be_visible()


def seed_people(state):
    state["social_people"] = [
        {"id": "user-2", "name": "Blair"},
        {"id": "user-3", "name": "Blair"},
    ]


def test_find_people_by_name_disambiguates_ids_and_sends_friend_request(
    frontend_page, api_state
):
    seed_people(api_state)
    page = frontend_page
    open_profile(page)
    panel = page.locator("#social-panel")
    panel.get_by_label("Find people by name or user ID", exact=True).fill("Blair")
    panel.get_by_role("button", name="Search people", exact=True).click()
    rows = panel.locator(".people-search-results > li")
    expect(rows).to_have_count(2)
    expect(rows.locator("code")).to_have_text(["user-2", "user-3"])
    rows.first.get_by_role("button", name="Add friend").click()
    expect(panel.locator("#sent-friend-requests")).to_contain_text("user-2")
    expect(panel.locator("#friends-list > li")).to_have_count(0)
    assert api_state["friendships"][0]["status"] == "pending"
    assert "@example.com" not in panel.inner_text()


def test_accept_and_remove_friend_preserves_board_access(frontend_page, api_state):
    seed_people(api_state)
    api_state["friendships"] = [
        {
            "id": "friend-1",
            "senderID": "user-2",
            "recipientID": "user-1",
            "status": "pending",
        }
    ]
    page = frontend_page
    open_profile(page)
    page.locator("#friend-requests").get_by_role(
        "button", name="Accept friend request"
    ).click()
    expect(page.locator("#friends-list")).to_contain_text("user-2")
    expect(page.locator("#friend-requests > li")).to_have_count(0)
    page.on("dialog", lambda dialog: dialog.accept())
    page.locator("#friends-list").get_by_role("button", name="Remove friend").click()
    expect(page.locator("#friends-list > li")).to_have_count(0)
    expect(page.locator("#account-boards")).to_contain_text("Family")


def test_social_privacy_controls_persist(frontend_page, api_state):
    page = frontend_page
    open_profile(page)
    panel = page.locator("#social-panel")
    expect(panel.get_by_label("Let people find me by display name")).to_be_checked()
    panel.get_by_label("Let people find me by display name").uncheck()
    panel.get_by_label("Accept new friend requests").uncheck()
    panel.get_by_label("Who can send me board invitations?").select_option("nobody")
    panel.get_by_role("button", name="Save social preferences").click()
    expect(panel).to_contain_text("Social preferences saved.")
    assert api_state["social_preferences"] == {
        "discoverable": False,
        "allow_friend_requests": False,
        "board_invites": "nobody",
        "onboarding_completed": True,
    }


def test_owner_can_search_a_friend_and_invite_from_board_settings(
    frontend_page, api_state
):
    seed_people(api_state)
    api_state["friendships"] = [
        {
            "id": "friend-1",
            "senderID": "user-1",
            "recipientID": "user-2",
            "status": "accepted",
        }
    ]
    page = frontend_page
    open_profile(page)
    board = page.locator("#account-boards > li").first
    board.locator("summary").click()
    board.get_by_label("Find someone to invite by name or user ID").fill("user-2")
    board.get_by_role("button", name="Search people", exact=True).click()
    board.get_by_role("button", name="Invite to board").click()
    expect(page.locator("#sent-board-invitations")).to_contain_text("Family")
    expect(page.locator("#sent-board-invitations")).to_contain_text("user-2")
    assert api_state["direct_invitations"][0]["status"] == "pending"


def test_accept_board_invitation_opens_new_board(frontend_page, api_state):
    seed_people(api_state)
    api_state["social_boards"] = [
        {"_id": "board-2", "boardName": "Invited board", "createdBy": "user-2"}
    ]
    api_state["direct_invitations"] = [
        {
            "id": "direct-1",
            "boardID": "board-2",
            "senderID": "user-2",
            "recipientID": "user-1",
            "status": "pending",
        }
    ]
    page = frontend_page
    open_profile(page)
    expect(page.locator("#board-invitations")).to_contain_text("Invited board")
    expect(page.locator("#account-boards")).not_to_contain_text("Invited board")
    page.locator("#board-invitations").get_by_role(
        "button", name="Accept board invitation"
    ).click()
    expect(page.locator("#modal-view")).not_to_be_visible()
    expect(page.locator("#board-heading")).to_have_text("Invited board Hearth")
    assert api_state["direct_invitations"][0]["status"] == "accepted"


def settle(page):
    """Let any already-resolved promise continuations run in the browser."""
    page.wait_for_timeout(150)  # Real time; unaffected by an installed fake clock.


@pytest.mark.parametrize("get_succeeds", [True, False])
def test_stale_preference_save_cannot_unlock_reopened_profile(
    frontend_page, api_state, get_succeeds
):
    page = frontend_page
    open_profile(page)
    panel = page.locator("#social-panel")
    save = panel.get_by_role("button", name="Save social preferences")
    controls = [
        panel.get_by_label("Let people find me by display name"),
        panel.get_by_label("Accept new friend requests"),
        panel.get_by_label("Who can send me board invitations?"),
        save,
    ]
    for control in controls:
        expect(control).to_be_enabled()

    held = {"patch": None, "get": None}
    path = "**/api/v1/users/me/social-preferences"

    def handler(route):
        method = route.request.method
        if method == "PATCH" and held["patch"] is None:
            held["patch"] = route
            page.evaluate("window.patchHeld = true")
        elif method == "GET" and held["get"] is None and held["patch"] is not None:
            held["get"] = route
            page.evaluate("window.getHeld = true")
        else:
            route.fallback()

    page.route(path, handler)
    save.click()
    page.wait_for_function("window.patchHeld === true")

    page.locator("#btn-account-back").click()
    expect(page.locator("#social-panel")).not_to_be_visible()
    page.locator("#navbar-user-display-name").click()
    page.wait_for_function("window.getHeld === true")
    for control in controls:
        expect(control).to_be_disabled()

    held["patch"].fulfill(
        content_type="application/json",
        body=json.dumps(
            {
                "discoverable": True,
                "allow_friend_requests": True,
                "board_invites": "friends",
                "onboarding_completed": True,
            }
        ),
    )
    settle(page)
    # The stale save finishing must not unlock controls the new GET still owns.
    for control in controls:
        expect(control).to_be_disabled()

    if get_succeeds:
        held["get"].fulfill(
            content_type="application/json",
            body=json.dumps(
                {
                    "discoverable": True,
                    "allow_friend_requests": True,
                    "board_invites": "friends",
                    "onboarding_completed": True,
                }
            ),
        )
        for control in controls:
            expect(control).to_be_enabled()
    else:
        held["get"].fulfill(
            status=503,
            content_type="application/json",
            body=json.dumps({"error": {"message": "Try again later."}}),
        )
        retry = panel.get_by_role("button", name="Retry social preferences")
        expect(retry).to_be_visible()
        settle(page)
        for control in controls:
            expect(control).to_be_disabled()
        page.unroute(path, handler)
        retry.click()
        for control in controls:
            expect(control).to_be_enabled()


def test_unread_row_seen_while_hidden_is_read_once_visible_without_scrolling(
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
    page.evaluate(
        "Object.defineProperty(document, 'hidden', {value: true, configurable: true}); "
        "document.dispatchEvent(new Event('visibilitychange'))"
    )
    page.locator("#navbar-user-display-name").click()
    row = page.locator("#friend-requests > li")
    expect(row).to_contain_text("Blair")
    # Scroll while document.hidden is still true, so the row becomes intersecting
    # now and nothing later (on becoming visible) changes the geometry.
    row.scroll_into_view_if_needed()
    expect(row).to_be_in_viewport()
    page.evaluate(
        "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
    )
    settle(page)  # Let the browser IntersectionObserver deliver its entries.

    def read_requests():
        return [
            item
            for item in api_state["requests"]
            if item[1] == "/social/notifications/read"
        ]

    page.clock.run_for(5000)
    settle(page)
    page.clock.run_for(5000)
    settle(page)
    assert not read_requests()
    assert api_state["friendships"][0].get("readAt") is None

    page.evaluate(
        "Object.defineProperty(document, 'hidden', "
        "{value: false, configurable: true}); "
        "document.dispatchEvent(new Event('visibilitychange'))"
    )
    page.clock.run_for(1000)
    for _ in range(10):
        if api_state["friendships"][0].get("readAt"):
            break
        page.clock.run_for(500)
        settle(page)
    assert api_state["friendships"][0].get("readAt")
    assert api_state["friendships"][0]["status"] == "pending"
    assert read_requests()
    expect(page.locator("#notification-count")).to_be_hidden()


def test_failed_friend_request_keeps_results_for_retry(frontend_page, api_state):
    seed_people(api_state)
    page = frontend_page
    open_profile(page)
    panel = page.locator("#social-panel")
    panel.get_by_label("Find people by name or user ID", exact=True).fill("user-2")
    panel.get_by_role("button", name="Search people", exact=True).click()

    def handler(route):
        return route.fulfill(
            status=503,
            content_type="application/json",
            body=json.dumps({"error": {"message": "Try again later."}}),
        )

    page.route("**/api/v1/friends/requests", handler)
    panel.get_by_role("button", name="Add friend").click()
    expect(panel.get_by_role("alert")).to_have_text("Try again later.")
    expect(panel.get_by_role("button", name="Add friend")).to_be_enabled()
    page.unroute("**/api/v1/friends/requests", handler)
    panel.get_by_role("button", name="Add friend").click()
    expect(page.locator("#sent-friend-requests")).to_contain_text("user-2")
