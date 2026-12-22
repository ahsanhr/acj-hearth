import re
from uuid import uuid4

import pytest
from playwright.sync_api import expect


@pytest.mark.fullstack
def test_shared_board_task_messages_and_cookie_session(
    browser, browser_context, fullstack_server
):
    page = browser_context.new_page()
    page.goto(fullstack_server)
    page.get_by_role("button", name="sign up").click()
    page.locator("#signup-name").fill("Full Stack Owner")
    page.locator("#signup-email").fill(f"owner-{uuid4().hex}@example.com")
    page.locator("#signup-password").fill("A sufficiently long Password9!")
    page.locator("#form-signup button[type=submit]").click()
    page.get_by_role("button", name="Save and continue").click()
    expect(page.locator("#workspace")).to_be_visible(timeout=10000)

    page.locator("#board-name").fill("Persistent board")
    page.locator("#form-board button[type=submit]").click()
    expect(page.locator("#board-heading")).to_contain_text(
        "Persistent board", timeout=10000
    )
    page.locator("#list-title").fill("Shared chores")
    page.locator("#form-list button[type=submit]").click()
    note = page.locator(".list-note")
    expect(note).to_contain_text("Shared chores", timeout=10000)
    task_form = note.locator(".task-editor")
    task_form.get_by_label("New task").fill("Real database task")
    task_form.get_by_role("button", name="Add task").click()
    expect(note.locator(".task-list")).to_contain_text(
        "Real database task", timeout=10000
    )

    task_checkbox = note.get_by_role("checkbox", name="Real database task")
    with page.expect_response(
        lambda response: (
            "/api/v1/tasks/" in response.url and response.request.method == "PATCH"
        )
    ) as task_saved:
        task_checkbox.check()
    assert task_saved.value.status == 200

    messages = note.locator(".messages-panel")
    messages.locator("summary").click()
    messages.get_by_label("New message").fill("Owner message")
    messages.get_by_role("button", name="Send message").click()
    expect(messages.locator(".message-text")).to_contain_text(
        "Owner message", timeout=10000
    )

    page.locator("#btn-invite").click()
    expect(page.locator("#invitation-link")).to_have_value(
        re.compile(r"https://127\.0\.0\.1:[0-9]+/#invite=.+"), timeout=10000
    )
    invite_url = page.locator("#invitation-link").input_value()

    member_context = browser.new_context(ignore_https_errors=True)
    try:
        member = member_context.new_page()
        member.goto(invite_url)
        member.get_by_role("button", name="sign up").click()
        member.locator("#signup-name").fill("Full Stack Member")
        member.locator("#signup-email").fill(f"member-{uuid4().hex}@example.com")
        member.locator("#signup-password").fill("Another sufficiently long Password8!")
        member.locator("#form-signup button[type=submit]").click()
        member.get_by_role("button", name="Save and continue").click()
        expect(member.locator("#workspace")).to_be_visible(timeout=10000)
        member.get_by_role("button", name="Join board").click()
        expect(member.locator("#invitation-token")).to_have_value("")
        member_note = member.locator(".list-note")
        expect(member_note).to_contain_text("Shared chores", timeout=10000)
        expect(member_note.get_by_role("button", name="Add task")).to_have_count(0)
        member_task = member_note.get_by_role("checkbox", name="Real database task")
        expect(member_task).to_be_checked()
        expect(member_task).to_be_disabled()
        member_messages = member_note.locator(".messages-panel")
        member_messages.locator("summary").click()
        expect(member_messages.locator(".message-text")).to_contain_text(
            "Owner message", timeout=10000
        )
        member_messages.get_by_label("New message").fill("Member reply")
        member_messages.get_by_role("button", name="Send message").click()
        expect(member_messages.locator(".message-text").last).to_have_text(
            "Member reply", timeout=10000
        )
    finally:
        member_context.close()

    cookies = browser_context.cookies()
    assert any(
        cookie["name"] == "__Secure-hearth_refresh"
        and cookie["httpOnly"]
        and cookie["secure"]
        for cookie in cookies
    )
    page.reload()
    expect(page.locator("#workspace")).to_be_visible(timeout=10000)
    expect(page.locator("#board-heading")).to_contain_text("Persistent board")
    expect(note.get_by_role("checkbox", name="Real database task")).to_be_checked()
    messages.locator("summary").click()
    expect(messages.locator(".message-text")).to_have_text(
        ["Owner message", "Member reply"]
    )
    page.get_by_role("button", name="Log out").click()
    expect(page.locator("#workspace")).to_be_hidden(timeout=10000)
    expect(page.locator("#view-login")).to_be_visible()
    page.reload()
    expect(page.locator("#view-welcome")).to_be_visible(timeout=10000)


@pytest.mark.fullstack
def test_profile_edits_preserve_identity_and_board_membership(
    browser_context, fullstack_server
):
    page = browser_context.new_page()
    page.goto(fullstack_server)
    email = f"profile-{uuid4().hex}@example.com"
    password = "A sufficiently long Password9!"
    new_password = "A different sufficiently long Password8!"
    new_email = f"changed-{uuid4().hex}@example.com"
    page.get_by_role("button", name="sign up").click()
    page.locator("#signup-name").fill("Profile Owner")
    page.locator("#signup-email").fill(email)
    page.locator("#signup-password").fill(password)
    page.locator("#form-signup button[type=submit]").click()
    page.get_by_role("button", name="Save and continue").click()
    expect(page.locator("#workspace")).to_be_visible(timeout=10000)
    page.locator("#board-name").fill("Profile board")
    page.locator("#form-board button[type=submit]").click()
    expect(page.locator("#board-heading")).to_contain_text(
        "Profile board", timeout=10000
    )
    page.locator("#navbar-user-display-name").click()
    uid = page.locator("#account-user-id").input_value()
    assert re.fullmatch(r"[0-9a-f]{24}", uid)
    preference = page.get_by_label("Let people find me by display name")
    expect(preference).to_be_checked()
    preference.uncheck()
    page.get_by_role("button", name="Save social preferences").click()
    expect(page.locator("#social-panel")).to_contain_text(
        "Social preferences saved.", timeout=10000
    )
    board = page.locator("#account-boards > li").first
    board.locator("summary").click()
    allow_links = board.get_by_label("Allow people to join using invitation links")
    expect(allow_links).to_be_checked()
    allow_links.uncheck()
    board.get_by_label("Board name", exact=True).fill("Renamed profile board")
    board.get_by_role("button", name="Save board settings").click()
    expect(page.locator("#account-status")).to_have_text(
        "Board settings saved.", timeout=10000
    )
    page.locator("#account-name").fill("Updated Profile Owner")
    page.locator("#account-email").fill(new_email)
    page.locator("#account-new-password").fill(new_password)
    page.locator("#account-confirm-password").fill(new_password)
    page.locator("#account-current-password").fill(password)
    page.get_by_role("button", name="Save account details").click()
    expect(page.locator("#view-login")).to_be_visible(timeout=10000)
    expect(page.locator("#login-email")).to_have_value(new_email)
    page.locator("#login-password").fill(new_password)
    page.locator("#form-login button[type=submit]").click()
    expect(page.locator("#workspace")).to_be_visible(timeout=10000)
    expect(page.locator("#navbar-user-display-name")).to_have_text(
        "Updated Profile Owner"
    )
    expect(page.locator("#board-heading")).to_contain_text(
        "Renamed profile board", timeout=10000
    )
    page.locator("#navbar-user-display-name").click()
    expect(page.locator("#account-user-id")).to_have_value(uid)
    expect(page.get_by_label("Let people find me by display name")).not_to_be_checked()
    board = page.locator("#account-boards > li").first
    expect(board.locator("h3")).to_have_text("Renamed profile board")
    expect(board.locator(":scope > p")).to_have_text("Owner")
    board.locator("summary").click()
    expect(
        board.get_by_label("Allow people to join using invitation links")
    ).not_to_be_checked()


@pytest.mark.fullstack
def test_friends_search_and_recipient_board_invitations(
    browser, browser_context, fullstack_server
):
    owner = browser_context.new_page()
    member_context = browser.new_context(ignore_https_errors=True)
    member = member_context.new_page()
    suffix = uuid4().hex[:10]
    owner_name, member_name = f"Friend Owner {suffix}", f"Friend Member {suffix}"

    def signup(page, name, email):
        page.goto(fullstack_server)
        page.get_by_role("button", name="sign up").click()
        page.locator("#signup-name").fill(name)
        page.locator("#signup-email").fill(email)
        page.locator("#signup-password").fill("A sufficiently long Password9!")
        page.locator("#form-signup button[type=submit]").click()
        page.get_by_role("button", name="Save and continue").click()
        expect(page.locator("#workspace")).to_be_visible(timeout=10000)

    try:
        signup(owner, owner_name, f"friend-owner-{suffix}@example.com")
        owner.locator("#board-name").fill("Social invitation board")
        owner.locator("#form-board button[type=submit]").click()
        expect(owner.locator("#board-heading")).to_contain_text(
            "Social invitation board", timeout=10000
        )
        signup(member, member_name, f"friend-member-{suffix}@example.com")
        member.locator("#navbar-user-display-name").click()
        member_id = member.locator("#account-user-id").input_value()
        owner.locator("#navbar-user-display-name").click()
        owner_id = owner.locator("#account-user-id").input_value()
        panel = owner.locator("#social-panel")
        panel.get_by_label("Find people by name or user ID", exact=True).fill(
            member_name[:-4]
        )
        panel.get_by_role("button", name="Search people", exact=True).click()
        expect(panel.locator(".people-search-results code")).to_have_text(
            member_id, timeout=10000
        )
        panel.get_by_role("button", name="Add friend").click()
        expect(owner.locator("#sent-friend-requests")).to_contain_text(
            member_id, timeout=10000
        )
        member.bring_to_front()
        expect(member.locator("#friend-requests")).to_contain_text(
            owner_id, timeout=15000
        )
        member.locator("#friend-requests").get_by_role(
            "button", name="Accept friend request"
        ).click()
        expect(member.locator("#friends-list")).to_contain_text(owner_id, timeout=10000)
        owner.bring_to_front()
        expect(owner.locator("#friends-list")).to_contain_text(member_id, timeout=15000)
        settings = owner.locator("#account-boards > li").first
        settings.locator("summary").click()
        settings.get_by_label("Find someone to invite by name or user ID").fill(
            member_name
        )
        settings.get_by_role("button", name="Search people", exact=True).click()
        settings.get_by_role("button", name="Invite to board").click()
        expect(owner.locator("#sent-board-invitations")).to_contain_text(
            member_id, timeout=10000
        )
        member.bring_to_front()
        expect(member.locator("#board-invitations")).to_contain_text(
            "Social invitation board", timeout=15000
        )
        expect(member.locator("#account-boards > li")).to_have_count(0)
        member.locator("#board-invitations").get_by_role(
            "button", name="Accept board invitation"
        ).click()
        expect(member.locator("#modal-view")).not_to_be_visible(timeout=10000)
        expect(member.locator("#board-heading")).to_contain_text(
            "Social invitation board", timeout=10000
        )
        owner.on("dialog", lambda dialog: dialog.accept())
        owner.locator("#friends-list").get_by_role(
            "button", name="Remove friend"
        ).click()
        expect(owner.locator("#friends-list > li")).to_have_count(0, timeout=10000)
        member.reload()
        expect(member.locator("#board-heading")).to_contain_text(
            "Social invitation board", timeout=10000
        )
        member.locator("#navbar-user-display-name").click()
        expect(member.locator("#account-user-id")).to_have_value(member_id)
        expect(member.locator("#account-boards")).to_contain_text(
            "Social invitation board"
        )
    finally:
        member_context.close()
