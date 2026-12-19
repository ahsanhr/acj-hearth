import json

import test_frontend
from playwright.sync_api import expect

api_state = test_frontend.api_state
frontend_page = test_frontend.frontend_page
sign_in = test_frontend.sign_in


def fail_api_request(page, method, path, message, status=503):
    def handler(route):
        route.fulfill(
            status=status,
            content_type="application/json",
            body=json.dumps({"error": {"message": message}}),
        )

    page.route(
        f"**/api/v1{path}",
        lambda route: (
            handler(route) if route.request.method == method else route.continue_()
        ),
    )


def test_home_invitation_failure_is_announced(frontend_page):
    page = frontend_page
    sign_in(page, open_board=False)
    fail_api_request(
        page,
        "POST",
        "/boards/invitations/bad-token/accept",
        "Invitation could not be accepted.",
        status=400,
    )

    page.locator("#invitation-token").fill("bad-token")
    page.get_by_role("button", name="Join board", exact=True).click()

    expect(page.get_by_role("alert")).to_have_text("Invitation could not be accepted.")
    expect(page.locator("#home-page")).to_be_visible()


def test_home_create_board_failure_is_announced(frontend_page):
    page = frontend_page
    sign_in(page, open_board=False)
    fail_api_request(page, "POST", "/boards/", "Cannot create board.")

    page.locator("#board-name").fill("Study group")
    page.get_by_role("button", name="Create board", exact=True).click()

    expect(page.get_by_role("alert")).to_have_text("Cannot create board.")
    expect(page.locator("#home-page")).to_be_visible()


def test_home_refresh_failure_is_announced(frontend_page):
    page = frontend_page
    sign_in(page, open_board=False)
    fail_api_request(page, "GET", "/boards/", "Cannot refresh boards.")

    page.locator("#btn-refresh").click()

    expect(page.get_by_role("alert")).to_have_text("Cannot refresh boards.")
    expect(page.locator("#home-page")).to_be_visible()
