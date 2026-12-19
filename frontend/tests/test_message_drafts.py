import test_frontend
from test_frontend import expect, sign_in

api_state = test_frontend.api_state
frontend_page = test_frontend.frontend_page


def open_messages(page):
    page.locator(".messages-panel summary").click()
    expect(page.get_by_role("button", name="Edit message").first).to_be_visible()


def first_message(page):
    return page.locator('[data-message-id="message-1"]')


def edit_textarea(page):
    return first_message(page).get_by_label("Edit message text")


def test_refresh_preserves_unsaved_message_edit(frontend_page):
    page = frontend_page
    sign_in(page)
    open_messages(page)
    first_message(page).get_by_role("button", name="Edit message").click()
    edit_textarea(page).fill("unsaved refresh draft")

    page.get_by_role("button", name="Refresh messages").click()
    expect(page.locator(".messages-content")).not_to_have_attribute("aria-busy", "true")

    expect(edit_textarea(page)).to_be_visible()
    expect(edit_textarea(page)).to_have_value("unsaved refresh draft")


def test_load_more_preserves_unsaved_message_edit(frontend_page, api_state):
    api_state["messages"].extend(
        {
            **api_state["messages"][0],
            "id": f"message-{index}",
            "createdAt": f"2026-12-01T12:{index:02}:00+00:00",
        }
        for index in range(2, 52)
    )
    page = frontend_page
    sign_in(page)
    open_messages(page)
    first_message(page).get_by_role("button", name="Edit message").click()
    edit_textarea(page).fill("unsaved pagination draft")

    page.get_by_role("button", name="Load more messages").click()

    expect(page.locator(".message-list > li")).to_have_count(51)
    expect(edit_textarea(page)).to_be_visible()
    expect(edit_textarea(page)).to_have_value("unsaved pagination draft")


def test_failed_message_save_preserves_draft(frontend_page, api_state):
    page = frontend_page
    sign_in(page)
    open_messages(page)
    first_message(page).get_by_role("button", name="Edit message").click()
    edit_textarea(page).fill("draft after failed save")
    api_state["fail_message_write"] = True

    first_message(page).get_by_role("button", name="Save message").click()

    expect(page.get_by_role("alert")).to_contain_text("Cannot save message.")
    expect(edit_textarea(page)).to_be_visible()
    expect(edit_textarea(page)).to_have_value("draft after failed save")


def test_successful_message_save_clears_draft(frontend_page, api_state):
    page = frontend_page
    sign_in(page)
    open_messages(page)
    first_message(page).get_by_role("button", name="Edit message").click()
    edit_textarea(page).fill("saved message")

    first_message(page).get_by_role("button", name="Save message").click()

    expect(page.locator(".message-text")).to_have_text("saved message")
    expect(edit_textarea(page)).to_be_hidden()
    assert api_state["messages"][0]["message"] == "saved message"


def test_cancel_edit_discards_draft(frontend_page):
    page = frontend_page
    sign_in(page)
    open_messages(page)
    first_message(page).get_by_role("button", name="Edit message").click()
    edit_textarea(page).fill("discard this draft")
    first_message(page).get_by_role("button", name="Cancel edit").click()
    first_message(page).get_by_role("button", name="Edit message").click()

    expect(edit_textarea(page)).to_have_value("Hello everyone")
