from playwright.sync_api import expect

pytest_plugins = ["test_frontend"]


def sign_in(page, open_board=True):
    page.locator("#btn-goto-login").click()
    page.locator("#login-email").fill("alex@example.com")
    page.locator("#login-password").fill("existing-password")
    page.locator("#form-login").get_by_role("button", name="enter", exact=True).click()
    # Clicking submit starts async login; wait until the session is established
    # before tests deliberately expire its token or launch protected requests.
    expect(page.locator("#home-page")).to_be_visible()
    if open_board:
        page.locator('[data-board-id="board-1"]').click()


def test_board_lists_survive_task_failure_and_retry(frontend_page, api_state):
    api_state["fail_task_read"] = True
    page = frontend_page
    sign_in(page)
    note = page.locator('[data-list-id="list-1"]')
    expect(note).to_be_visible()
    expect(note.locator(".task-list li")).to_have_count(0)
    expect(note.get_by_text("Tasks could not be loaded.")).to_be_visible()
    api_state["fail_task_read"] = False
    note.get_by_role("button", name="Retry loading tasks").click()
    expect(note.locator(".task-list li")).to_have_count(1)
    expect(note.locator(".task-list")).to_contain_text("Wash dishes")


def test_board_task_pages_append_without_dropping_existing_tasks(
    frontend_page, api_state
):
    template = api_state["tasks"][0]
    api_state["tasks"] = [
        {**template, "_id": f"task-{index:03}", "title": f"Task {index}"}
        for index in range(55)
    ]
    page = frontend_page
    sign_in(page)
    note = page.locator('[data-list-id="list-1"]')
    expect(note.locator(".task-list li")).to_have_count(50)
    note.get_by_role("button", name="Load more tasks").click()
    expect(note.locator(".task-list li")).to_have_count(55)
    expect(note.locator(".task-list")).to_contain_text("Task 54")
    expect(note.get_by_role("button", name="Load more tasks")).to_have_count(0)


def test_board_list_pages_append_without_replacing_existing_notes(
    frontend_page, api_state
):
    api_state["lists"] = [
        {
            "_id": f"list-{index:03}",
            "boardID": "board-1",
            "ownerID": "user-2",
            "title": f"List {index}",
        }
        for index in range(101)
    ]
    page = frontend_page
    sign_in(page)
    expect(page.locator(".list-note")).to_have_count(100)
    page.get_by_role("button", name="Load more lists").click()
    expect(page.locator(".list-note")).to_have_count(101)
    expect(page.locator(".list-note").last).to_contain_text("List 100")


def test_home_board_pages_append_and_keep_navigation_options(frontend_page, api_state):
    api_state["boards"] = [
        {
            "_id": f"board-{index:03}",
            "boardName": f"Board {index}",
            "createdBy": "user-1",
        }
        for index in range(101)
    ]
    page = frontend_page
    sign_in(page, open_board=False)
    expect(page.locator(".board-card")).to_have_count(100)
    page.get_by_role("button", name="Load more boards").click()
    expect(page.locator(".board-card")).to_have_count(101)
    expect(page.locator("#board-select option")).to_have_count(102)


def test_reload_direct_link_to_authorized_board_beyond_first_page(
    frontend_page, api_state
):
    api_state["boards"].extend(
        {
            "_id": f"board-{index:03}",
            "boardName": f"Board {index}",
            "createdBy": "user-1",
        }
        for index in range(1, 101)
    )
    page = frontend_page
    sign_in(page, open_board=False)
    api_state["restored"] = True
    page.evaluate("window.location.hash = '#board=board-100'")
    page.reload()
    expect(page.locator("#board-heading")).to_have_text("Board 100 Hearth")
    expect(page.locator("#app-error")).not_to_be_visible()


def test_api_refresh_is_coalesced_for_concurrent_401s(frontend_page, api_state):
    api_state["lists"].append(
        {"_id": "list-2", "boardID": "board-1", "ownerID": "user-2", "title": "Other"}
    )
    page = frontend_page
    sign_in(page, open_board=False)
    api_state["expire_tasks"] = True
    before = api_state["refreshes"]
    page.evaluate(
        """async () => {
          const { api } = await import('/js/api.js');
          return Promise.all([
            api('/lists/list-1/tasks/page'),
            api('/lists/list-2/tasks/page'),
          ]);
        }"""
    )
    assert api_state["refreshes"] == before + 1
