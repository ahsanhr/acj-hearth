import json
import re
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

FRONTEND_PATH = Path(__file__).resolve().parents[1]


@pytest.fixture
def api_state():
    return {
        "user": {"id": "user-1", "name": "Alex", "email": "alex@example.com"},
        "boards": [{"_id": "board-1", "boardName": "Family", "createdBy": "user-1"}],
        "lists": [
            {
                "_id": "list-1",
                "boardID": "board-1",
                "ownerID": "user-1",
                "title": "My chores",
            }
        ],
        "tasks": [
            {
                "_id": "task-1",
                "listID": "list-1",
                "title": "Wash dishes",
                "description": "After dinner",
                "dueDate": "2026-12-01",
                "completed": False,
            }
        ],
        "messages": [
            {
                "id": "message-1",
                "listID": "list-1",
                "userID": "user-1",
                "author": "Alex",
                "message": "Hello everyone",
                "createdAt": "2026-12-01T12:00:00+00:00",
                "deleted": False,
                "replyTo": None,
            }
        ],
        "fail_message_write": False,
        "fail_message_read": False,
        "expire_messages": False,
        "requests": [],
        "restored": False,
        "refreshes": 0,
        "fail_login": False,
        "expire_tasks": False,
        "fail_task_read": False,
        "fail_refresh": False,
        "fail_task_write": False,
        "fail_position_write": False,
    }


def mock_api(route, state):
    request = route.request
    path = urlparse(request.url).path.removeprefix("/api/v1")
    method = request.method
    body = request.post_data_json if request.post_data else None
    state["requests"].append((method, path, body, request.headers))

    def respond(data=None, status=200):
        route.fulfill(
            status=status,
            content_type="application/json",
            body="" if status == 204 else json.dumps(data),
        )

    def fail(message, status=401):
        respond({"error": {"message": message}}, status)

    if path == "/auth/refresh":
        state["refreshes"] += 1
        if not state["restored"] or state["fail_refresh"]:
            fail("Your session could not be renewed. Please sign in again.")
        else:
            respond({"access_token": "renewed-token"})
    elif path == "/auth/login":
        if state["fail_login"]:
            fail("Invalid email or password.")
        else:
            state["restored"] = True
            respond({"access_token": "login-token"})
    elif path == "/auth/logout":
        state["restored"] = False
        respond(status=204)
    elif path == "/users" and method == "POST":
        state["social_preferences"] = {
            "discoverable": body.get("discoverable", True),
            "allow_friend_requests": True,
            "board_invites": "friends",
            "onboarding_completed": False,
        }
        state["user"]["email"] = body["email"]
        respond(state["user"], 201)
    elif (
        path.startswith("/friends")
        or path.startswith("/board-invitations")
        or path == "/users/search"
        or path.endswith("/social-preferences")
        or path.endswith("/direct-invitations")
        or path.startswith("/social/")
        or path.endswith("/block")
        or path == "/users/me/blocked"
    ):
        mock_social(route, state, path, method, body, respond, fail)
    elif path == "/users/me":
        if method == "PATCH":
            if state.get("fail_profile"):
                fail("Current password is incorrect.", 400)
                return
            state["user"].update(
                {key: body[key] for key in ("name", "email") if key in body}
            )
        respond(state["user"])
    elif not request.headers.get("authorization"):
        fail("Authentication required.")
    elif path == "/boards/":
        if method == "POST":
            board = {"_id": "board-2", **body}
            state["boards"].append(board)
            respond(board, 201)
        else:
            respond(state["boards"])
    elif path == "/boards/page":
        all_boards = sorted(state["boards"], key=lambda row: row["_id"])
        cursor = parse_qs(urlparse(request.url).query).get("cursor", [None])[0]
        if cursor:
            all_boards = [row for row in all_boards if row["_id"] > cursor]
        page = all_boards[:100]
        respond(
            {
                "items": page,
                "nextCursor": page[-1]["_id"] if len(all_boards) > 100 else None,
            }
        )
    elif (
        path.startswith("/boards/")
        and method in {"GET", "PATCH"}
        and len(path.split("/")) == 3
    ):
        board_id = path.split("/")[2]
        board = next((row for row in state["boards"] if row["_id"] == board_id), None)
        if board is None:
            fail("Board not found.", 404)
        else:
            if method == "PATCH":
                board.update(body)
            respond(board)
    elif path.endswith("/snapshot"):
        if state["expire_tasks"] and request.headers.get("authorization") != (
            "Bearer renewed-token"
        ):
            fail("Authentication required.")
            return
        board_id = path.split("/")[2]
        all_lists = sorted(
            (row for row in state["lists"] if row["boardID"] == board_id),
            key=lambda row: row["_id"],
        )
        query = parse_qs(urlparse(request.url).query)
        cursor = query.get("lists_cursor", [None])[0]
        if cursor:
            all_lists = [row for row in all_lists if row["_id"] > cursor]
        lists = all_lists[:100]
        failed = [row["_id"] for row in lists] if state["fail_task_read"] else []
        task_rows = {
            row["_id"]: [
                task for task in state["tasks"] if task["listID"] == row["_id"]
            ]
            for row in lists
        }
        respond(
            {
                "lists": lists,
                "tasks": {}
                if failed
                else {key: rows[:50] for key, rows in task_rows.items()},
                "taskCursors": {}
                if failed
                else {
                    key: rows[49]["_id"]
                    for key, rows in task_rows.items()
                    if len(rows) > 50
                },
                "taskErrors": failed,
                "listsCursor": lists[-1]["_id"] if len(all_lists) > 100 else None,
                "ownsList": any(
                    row["ownerID"] == state["user"]["id"]
                    for row in state["lists"]
                    if row["boardID"] == board_id
                ),
            }
        )
    elif path.startswith("/boards/") and path.endswith("/settings"):
        board_id = path.split("/")[2]
        board = next(row for row in state["boards"] if row["_id"] == board_id)
        respond({"allowInviteLinks": board.get("allowInviteLinks", True)})
    elif path.endswith("/lists/"):
        board_id = path.split("/")[2]
        if method == "POST":
            todo_list = {"_id": "list-2", "boardID": board_id, **body}
            state["lists"].append(todo_list)
            respond(todo_list, 201)
        else:
            respond([row for row in state["lists"] if row["boardID"] == board_id])
    elif path.startswith("/lists/") and path.endswith("/messages/"):
        list_id = path.split("/")[2]
        if (
            state["expire_messages"]
            and request.headers["authorization"] != "Bearer renewed-token"
        ):
            fail("Authentication required.")
        elif method == "POST":
            if state["fail_message_write"]:
                fail("Cannot save message.", 503)
                return
            message = {
                "id": f"message-{len(state['messages']) + 1}",
                "listID": list_id,
                "userID": state["user"]["id"],
                "author": state["user"]["name"],
                "createdAt": "2026-12-02T12:00:00+00:00",
                "deleted": False,
                "replyTo": None,
                **body,
            }
            state["messages"].append(message)
            respond(message, 201)
        elif state["fail_message_read"]:
            fail("Cannot load messages.", 503)
        else:
            params = parse_qs(urlparse(request.url).query)
            offset = 50 if params.get("cursor") == ["next+page/="] else 0
            messages = sorted(
                [row for row in state["messages"] if row["listID"] == list_id],
                key=lambda row: (row["createdAt"], row["id"]),
            )
            respond(
                {
                    "items": messages[offset : offset + 50],
                    "nextCursor": "next+page/="
                    if len(messages) > offset + 50
                    else None,
                }
            )
    elif path.startswith("/messages/"):
        if state["fail_message_write"]:
            fail("Cannot save message.", 503)
            return
        message = next(
            row for row in state["messages"] if row["id"] == path.split("/")[2]
        )
        if method == "DELETE":
            message.update(
                {
                    "userID": None,
                    "author": "DELETED-USER",
                    "message": "message deleted",
                    "deleted": True,
                }
            )
        else:
            message.update(body)
        respond(message)
    elif path.startswith("/lists/") and (
        path.endswith("/tasks/") or path.endswith("/tasks/page")
    ):
        list_id = path.split("/")[2]
        if state["fail_task_read"]:
            fail("Cannot load tasks.", 503)
        elif state["expire_tasks"] and request.headers["authorization"] != (
            "Bearer renewed-token"
        ):
            fail("Authentication required.")
        elif method == "POST":
            task = {"_id": "task-2", "listID": list_id, "completed": False, **body}
            state["tasks"].append(task)
            respond(task, 201)
        else:
            rows = [row for row in state["tasks"] if row["listID"] == list_id]
            cursor = parse_qs(urlparse(request.url).query).get("cursor", [None])[0]
            if cursor:
                rows = [row for row in rows if row["_id"] > cursor]
            page = rows[:50]
            if path.endswith("/page"):
                respond(
                    {
                        "items": page,
                        "nextCursor": page[-1]["_id"] if len(rows) > 50 else None,
                    }
                )
            else:
                respond(rows[:50])
    elif path.startswith("/lists/") and method == "PATCH":
        if state["fail_position_write"]:
            fail("Cannot save note position.", 503)
            return
        todo_list = next(
            row for row in state["lists"] if row["_id"] == path.split("/")[2]
        )
        todo_list.update(body)
        respond(todo_list)
    elif path.startswith("/tasks/"):
        task_id = path.split("/")[2]
        if state["fail_task_write"]:
            fail("Cannot save task.", 503)
            return
        task = next(row for row in state["tasks"] if row["_id"] == task_id)
        if method == "DELETE":
            state["tasks"].remove(task)
            respond({"message": "Deleted"})
        else:
            task.update(body)
            respond(task)
    elif path.endswith("/invitations") and method == "POST":
        respond(
            {"id": "invitation-1", "token": "share-token", "expiresAt": "2026-12-01"},
            201,
        )
    elif path.endswith("/invitations") and method == "GET":
        respond(state.get("invitations", []))
    elif "/invitations/" in path and method == "DELETE":
        invitation = next(
            row for row in state["invitations"] if row["id"] == path.split("/")[-1]
        )
        invitation["revoked"] = True
        respond({"id": invitation["id"], "revoked": True})
    elif path == "/boards/invitations/accept":
        respond({"boardID": "board-1"})
    else:
        fail(f"Unexpected API request: {method} {path}", 404)


def mock_social(route, state, path, method, body, respond, fail):
    actor = state["user"]["id"]
    people = {person["id"]: person for person in state.get("social_people", [])}
    people[actor] = {key: state["user"][key] for key in ("id", "name")}
    friendships = state.setdefault("friendships", [])
    invitations = state.setdefault("direct_invitations", [])
    query = parse_qs(urlparse(route.request.url).query)
    if path == "/social/notifications":
        unread_friends = sum(
            row["status"] == "pending"
            and row["recipientID"] == actor
            and row.get("readAt") is None
            for row in friendships
        )
        unread_boards = sum(
            row["status"] == "pending"
            and row["recipientID"] == actor
            and row.get("readAt") is None
            for row in invitations
        )
        respond(
            {
                "friendRequests": unread_friends,
                "boardInvitations": unread_boards,
                "total": unread_friends + unread_boards,
            }
        )
    elif path == "/social/notifications/read":
        marked = 0
        for key, collection in (
            ("friend_requests", friendships),
            ("board_invitations", invitations),
        ):
            for item in body[key]:
                for row in collection:
                    if (
                        row["id"] == item["id"]
                        and row["recipientID"] == actor
                        and row.get("readAt") is None
                    ):
                        row["readAt"] = "2026-12-20T12:00:01+00:00"
                        marked += 1
        respond({"marked": marked})
    elif path == "/users/me/blocked":
        respond(
            {
                "items": [
                    {"id": row["id"], "person": people[row["blockedID"]]}
                    for row in state.get("user_blocks", [])
                    if row["blockerID"] == actor
                ],
                "nextCursor": None,
            }
        )
    elif path.endswith("/block"):
        target = path.split("/")[2]
        if method == "DELETE":
            state["user_blocks"] = [
                row
                for row in state.get("user_blocks", [])
                if row["blockerID"] != actor or row["blockedID"] != target
            ]
            respond({"status": "unblocked"})
        else:
            blocks = state.setdefault("user_blocks", [])
            blocks.append(
                {
                    "id": f"block-{len(blocks) + 1}",
                    "blockerID": actor,
                    "blockedID": target,
                }
            )
            for row in friendships:
                if {row["senderID"], row["recipientID"]} == {actor, target}:
                    row["status"] = "removed"
            for row in invitations:
                if {row["senderID"], row["recipientID"]} == {actor, target} and row[
                    "status"
                ] == "pending":
                    row["status"] = "cancelled"
            respond({"status": "blocked"})
    elif path.endswith("/social-preferences"):
        prefs = state.setdefault(
            "social_preferences",
            {
                "discoverable": True,
                "allow_friend_requests": True,
                "board_invites": "friends",
                "onboarding_completed": True,
            },
        )
        if method == "PATCH":
            prefs.update(body)
        respond(prefs)
    elif path == "/users/search":
        term = query["q"][0].casefold()
        rows = []
        for person in people.values():
            if person["id"] == actor or (
                term not in person["name"].casefold() and term != person["id"]
            ):
                continue
            if any(
                {row["blockerID"], row["blockedID"]} == {actor, person["id"]}
                for row in state.get("user_blocks", [])
            ):
                continue
            relationship = "none"
            for row in friendships:
                if {row["senderID"], row["recipientID"]} == {actor, person["id"]}:
                    if row["status"] == "accepted":
                        relationship = "friend"
                    elif row["status"] == "pending":
                        relationship = (
                            "outgoing" if row["senderID"] == actor else "incoming"
                        )
            rows.append({**person, "relationship": relationship})
        respond({"items": rows, "nextCursor": None})
    elif path == "/friends":
        view = query.get("view", ["friends"])[0]
        rows = []
        for row in friendships:
            if actor not in (row["senderID"], row["recipientID"]):
                continue
            if view == "friends" and row["status"] != "accepted":
                continue
            if view != "friends" and (
                row["status"] != "pending"
                or (row["senderID"] == actor) != (view == "outgoing")
            ):
                continue
            other = row["recipientID"] if row["senderID"] == actor else row["senderID"]
            rows.append(
                {
                    "id": row["id"],
                    "person": people[other],
                    "status": row["status"],
                    "createdAt": row.setdefault(
                        "createdAt", "2026-12-20T12:00:00+00:00"
                    ),
                    "unread": view == "incoming" and row.get("readAt") is None,
                }
            )
        respond({"items": rows, "nextCursor": None})
    elif path == "/friends/requests":
        row = {
            "id": f"friend-{len(friendships) + 1}",
            "senderID": actor,
            "recipientID": body["user_id"],
            "status": "pending",
        }
        friendships.append(row)
        respond({"id": row["id"], "status": row["status"]}, 201)
    elif path.startswith("/friends/requests/"):
        row = next(row for row in friendships if row["id"] == path.split("/")[-2])
        row["status"] = {
            "accept": "accepted",
            "decline": "declined",
            "cancel": "cancelled",
        }[path.split("/")[-1]]
        respond({"id": row["id"], "status": row["status"]})
    elif path.startswith("/friends/") and method == "DELETE":
        other = path.split("/")[-1]
        for row in friendships:
            if {row["senderID"], row["recipientID"]} == {actor, other}:
                row["status"] = "removed"
        respond({"status": "removed"})
    elif path.endswith("/direct-invitations"):
        row = {
            "id": f"direct-{len(invitations) + 1}",
            "boardID": path.split("/")[2],
            "senderID": actor,
            "recipientID": body["user_id"],
            "status": "pending",
        }
        invitations.append(row)
        respond({"id": row["id"], "status": row["status"]}, 201)
    elif path == "/board-invitations":
        incoming = query.get("direction", ["incoming"])[0] == "incoming"
        boards = {
            row["_id"]: row
            for row in [*state["boards"], *state.get("social_boards", [])]
        }
        rows = []
        for row in invitations:
            if (
                row["status"] != "pending"
                or row["recipientID" if incoming else "senderID"] != actor
            ):
                continue
            rows.append(
                {
                    "id": row["id"],
                    "boardID": row["boardID"],
                    "boardName": boards[row["boardID"]]["boardName"],
                    "person": people[
                        row["senderID"] if incoming else row["recipientID"]
                    ],
                    "expiresAt": "2099-01-01T00:00:00Z",
                    "createdAt": row.setdefault(
                        "createdAt", "2026-12-20T12:00:00+00:00"
                    ),
                    "unread": incoming and row.get("readAt") is None,
                }
            )
        respond({"items": rows, "nextCursor": None})
    elif path.startswith("/board-invitations/"):
        row = next(row for row in invitations if row["id"] == path.split("/")[-2])
        action = path.split("/")[-1]
        row["status"] = {
            "accept": "accepted",
            "decline": "declined",
            "cancel": "cancelled",
        }[action]
        if action == "accept":
            board = next(
                row2
                for row2 in state.get("social_boards", [])
                if row2["_id"] == row["boardID"]
            )
            state["boards"].append(board)
        respond({"id": row["id"], "status": row["status"], "boardID": row["boardID"]})
    else:
        fail("Unexpected social request", 404)


@pytest.fixture
def frontend_page(api_state):
    handler = partial(SimpleHTTPRequestHandler, directory=str(FRONTEND_PATH))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.route("**/api/v1/**", lambda route: mock_api(route, api_state))
                page.goto(f"http://127.0.0.1:{server.server_port}/")
                yield page
            finally:
                browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def sign_in(page, open_board=True):
    page.locator("#btn-goto-login").click()
    page.locator("#login-email").fill("alex@example.com")
    page.locator("#login-password").fill("existing-password")
    page.locator("#form-login").get_by_role("button", name="enter", exact=True).click()
    expect(page.locator("#home-page")).to_be_visible()
    expect(page.locator("#board-cards")).to_contain_text("Family")
    if open_board:
        page.locator('[data-board-id="board-1"]').click()
        expect(page.locator("#lists")).to_contain_text("My chores")


def test_login_loads_board_and_logout(frontend_page, api_state):
    page = frontend_page
    expect(page.locator("#view-welcome")).to_be_visible()
    sign_in(page)
    expect(page.locator("#modal-view")).not_to_be_visible()
    expect(page.locator("#board-heading")).to_have_text("Family Hearth")
    expect(page.get_by_role("checkbox", name="Wash dishes")).not_to_be_checked()
    assert any(
        headers.get("authorization") == "Bearer login-token"
        for _, path, _, headers in api_state["requests"]
        if path == "/boards/page"
    )
    page.locator("#btn-logout").click()
    expect(page.locator("#view-login")).to_be_visible()
    expect(page.locator("#workspace")).not_to_be_visible()
    assert page.evaluate("localStorage.length") == 0


def test_account_view_lists_owned_and_shared_boards(frontend_page, api_state):
    api_state["boards"].append(
        {"_id": "board-2", "boardName": "Shared chores", "createdBy": "user-2"}
    )
    page = frontend_page
    sign_in(page)
    account_button = page.get_by_role("button", name="Alex", exact=True)
    expect(account_button).to_have_css("text-decoration-line", "underline")
    account_button.hover()
    expect(account_button).to_have_css("cursor", "pointer")
    account_button.click()
    account = page.locator("#view-account")
    expect(account).to_be_visible()
    expect(account.get_by_role("heading", name="Alex", exact=True)).to_be_visible()
    expect(account.locator("#account-boards > li h3")).to_have_text(
        ["Family", "Shared chores"]
    )
    expect(account.locator("#account-boards > li > p")).to_have_text(
        ["Owner", "Member"]
    )
    account.get_by_role("button", name="Back", exact=True).click()
    expect(page.locator("#modal-view")).not_to_be_visible()
    expect(page.locator("#lists")).to_contain_text("My chores")
    expect(page).to_have_url(re.compile(r"#board=board-1$"))


def test_signup_registers_then_saves_name(frontend_page, api_state):
    page = frontend_page
    page.locator("#btn-goto-signup").click()
    page.locator("#signup-name").fill("Taylor")
    page.locator("#signup-email").fill("taylor@example.com")
    page.locator("#signup-password").fill("a-long-password1!")
    page.locator("#form-signup").get_by_role("button", name="enter").click()
    page.get_by_role("button", name="Save and continue").click()
    expect(page.get_by_role("button", name="Taylor", exact=True)).to_be_visible()
    registration = next(
        body
        for method, path, body, _ in api_state["requests"]
        if method == "POST" and path == "/users"
    )
    assert registration == {
        "email": "taylor@example.com",
        "password": "a-long-password1!",
        "discoverable": True,
    }
    assert any(
        method == "PATCH"
        and path == "/users/me"
        and body == {"name": "Taylor", "current_password": "a-long-password1!"}
        for method, path, body, _ in api_state["requests"]
    )


def test_login_error_keeps_form_visible(frontend_page, api_state):
    api_state["fail_login"] = True
    page = frontend_page
    page.locator("#btn-goto-login").click()
    page.locator("#login-email").fill("alex@example.com")
    page.locator("#login-password").fill("wrong")
    page.locator("#form-login").get_by_role("button", name="enter", exact=True).click()
    expect(page.locator("#auth-error")).to_have_text("Invalid email or password.")
    expect(page.locator("#view-login")).to_be_visible()
    expect(page.locator("#form-login button[type=submit]")).to_be_enabled()


def test_create_board_and_list(frontend_page, api_state):
    page = frontend_page
    sign_in(page, open_board=False)
    page.locator("#board-name").fill("Study group")
    page.get_by_role("button", name="Create board", exact=True).click()
    expect(page.locator("#board-heading")).to_have_text("Study group Hearth")
    page.locator("#list-title").fill("Homework")
    page.get_by_role("button", name="Create my list").click()
    expect(page.locator("#lists")).to_contain_text("Homework")
    expect(page.locator("#form-list")).not_to_be_visible()
    assert api_state["lists"][-1]["boardID"] == "board-2"
    assert api_state["lists"][-1]["ownerID"] == "user-1"


def test_task_create_complete_edit_delete(frontend_page, api_state):
    page = frontend_page
    sign_in(page)
    note = page.locator('[data-list-id="list-1"]')
    note.get_by_label("New task", exact=True).fill("Buy milk")
    note.get_by_role("button", name="Add task", exact=True).click()
    row = note.locator('[data-task-id="task-2"]')
    checkbox = row.get_by_role("checkbox", name="Buy milk")
    checkbox.check()
    expect(row.locator(".completed")).to_have_text("Buy milk")
    row.get_by_role("button", name="Edit", exact=True).click()
    row.get_by_label("Title", exact=True).fill("Buy oat milk")
    row.get_by_label("Description", exact=True).fill("Two cartons")
    row.get_by_label("Due date", exact=True).fill("2026-12-15")
    row.get_by_role("button", name="Save", exact=True).click()
    expect(row).to_contain_text("Buy oat milk")
    expect(row).to_contain_text("Two cartons")
    expect(row).to_contain_text("2026-12-15")
    page.once("dialog", lambda dialog: dialog.accept())
    row.get_by_role("button", name="Delete", exact=True).click()
    expect(row).to_have_count(0)
    assert len(api_state["tasks"]) == 1


def test_task_failure_rolls_back_checkbox(frontend_page, api_state):
    page = frontend_page
    sign_in(page)
    api_state["fail_task_write"] = True
    checkbox = page.get_by_role("checkbox", name="Wash dishes")
    checkbox.check()
    expect(page.locator("#app-error")).to_have_text("Cannot save task.")
    expect(checkbox).not_to_be_checked()
    expect(checkbox).to_be_enabled()


def test_invitations_and_link_prefill(frontend_page, api_state):
    page = frontend_page
    page.goto(f"{page.url.split('#', 1)[0]}?fresh=1#invite=share-token")
    expect(page.locator("#invitation-token")).to_have_value("share-token")
    sign_in(page, open_board=False)
    expect(page.locator("#invitation-token")).to_have_value("share-token")
    page.get_by_role("button", name="Join board", exact=True).click()
    expect(page.locator("#invitation-token")).to_have_value("")
    acceptance = [
        request
        for request in api_state["requests"]
        if request[1] == "/boards/invitations/accept"
    ]
    assert acceptance[-1][0:3] == (
        "POST",
        "/boards/invitations/accept",
        {"token": "share-token"},
    )
    expect(page).not_to_have_url(re.compile(r"invite="))
    page.get_by_role("button", name="Invite members").click()
    expect(page.locator("#invitation-link")).to_have_value(
        re.compile(r"#invite=share-token$")
    )
    link = page.locator("#invitation-link").input_value()
    page.get_by_role("link", name="Home", exact=True).click()
    page.locator("#invitation-token").fill(link)
    page.get_by_role("button", name="Join board", exact=True).click()
    expect(page.locator("#invitation-token")).to_have_value("")


def test_restore_and_parallel_request_refresh(frontend_page, api_state):
    page = frontend_page
    api_state["restored"] = True
    api_state["lists"].append(
        {"_id": "list-2", "boardID": "board-1", "ownerID": "user-2", "title": "Other"}
    )
    page.reload()
    expect(page.locator("#home-page")).to_be_visible()
    page.locator('[data-board-id="board-1"]').click()
    expect(page.locator("#lists")).to_contain_text("My chores")
    before = api_state["refreshes"]
    # Login issues a different token, so both task fetches will return 401.
    page.locator("#btn-logout").click()
    page.locator("#login-email").fill("alex@example.com")
    page.locator("#login-password").fill("password")
    api_state["expire_tasks"] = True
    page.locator("#form-login").get_by_role("button", name="enter", exact=True).click()
    page.locator('[data-board-id="board-1"]').click()
    expect(page.locator("#lists")).to_contain_text("Other")
    assert api_state["refreshes"] == before + 1


def test_failed_renewal_returns_to_login(frontend_page, api_state):
    page = frontend_page
    sign_in(page)
    api_state["expire_tasks"] = True
    api_state["fail_refresh"] = True
    page.locator("#btn-refresh").click()
    expect(page.locator("#view-login")).to_be_visible()
    expect(page.locator("#auth-error")).to_contain_text("could not be renewed")
    expect(page.locator("#workspace")).not_to_be_visible()


def test_non_owner_has_read_only_tasks_and_safe_text(frontend_page, api_state):
    api_state["boards"][0]["createdBy"] = "user-2"
    api_state["lists"][0]["ownerID"] = "user-2"
    api_state["tasks"][0]["title"] = '<img src=x onerror="alert(1)">'
    page = frontend_page
    sign_in(page)
    note = page.locator('[data-list-id="list-1"]')
    expect(note.get_by_role("checkbox")).to_be_disabled()
    expect(note.get_by_role("button", name="Edit", exact=True)).to_have_count(0)
    expect(note.get_by_role("button", name="Add task", exact=True)).to_have_count(0)
    expect(page.locator("#btn-invite")).not_to_be_visible()
    expect(note).to_contain_text('<img src=x onerror="alert(1)">')
    expect(note.locator("img")).to_have_count(0)
    expect(note.locator(".note-handle")).to_have_count(0)


def test_home_lists_boards_and_navigation_history(frontend_page, api_state):
    api_state["boards"].append(
        {"_id": "board-2", "boardName": "Friends", "createdBy": "user-2"}
    )
    page = frontend_page
    sign_in(page, open_board=False)
    expect(page.get_by_role("navigation", name="Main navigation")).to_be_visible()
    expect(page.locator("#board-cards .board-card")).to_have_count(2)
    expect(page.locator('[data-board-id="board-2"]')).to_contain_text("Shared with you")
    page.locator('[data-board-id="board-2"]').click()
    expect(page.locator("#board-heading")).to_have_text("Friends Hearth")
    expect(page.locator("#home-page")).not_to_be_visible()
    page.get_by_role("link", name="Home", exact=True).click()
    expect(page.locator("#home-page")).to_be_visible()
    page.go_back()
    expect(page.locator("#board-heading")).to_have_text("Friends Hearth")
    page.reload()
    expect(page.locator("#board-heading")).to_have_text("Friends Hearth")
    expect(page.locator("#board-content")).to_be_visible()


def drag_note(page, dx, dy):
    handle = page.locator('[data-list-id="list-1"] .note-handle')
    box = handle.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx, y + dy, steps=8)
    page.mouse.up()


def test_note_drag_is_saved_and_restored(frontend_page, api_state):
    page = frontend_page
    sign_in(page)
    note = page.locator('[data-list-id="list-1"]')
    original = note.evaluate("node => ({ x: node.offsetLeft, y: node.offsetTop })")
    drag_note(page, 150, 80)
    expect(page.locator("#app-status")).to_have_text("Note position saved.")
    expected = {"x": original["x"] + 150, "y": original["y"] + 80}
    assert api_state["lists"][0]["position"] == expected
    page.reload()
    expect(page.locator("#lists")).to_contain_text("My chores")
    expect(note).to_have_css("left", f"{expected['x']}px")
    expect(note).to_have_css("top", f"{expected['y']}px")
    # Task controls remain usable after moving the note.
    note.get_by_role("checkbox", name="Wash dishes").check()
    expect(note.locator(".completed")).to_have_text("Wash dishes")


def test_failed_note_save_rolls_back(frontend_page, api_state):
    page = frontend_page
    sign_in(page)
    api_state["fail_position_write"] = True
    note = page.locator('[data-list-id="list-1"]')
    original = note.evaluate("node => node.style.left")
    drag_note(page, 120, 50)
    expect(page.locator("#app-error")).to_have_text("Cannot save note position.")
    expect(note).to_have_css("left", original)
    expect(note.locator(".note-handle")).to_be_enabled()
    assert "position" not in api_state["lists"][0]


def test_note_keyboard_movement_is_bounded(frontend_page, api_state):
    page = frontend_page
    sign_in(page)
    handle = page.get_by_role("button", name="Move My chores", exact=True)
    handle.focus()
    handle.press("Shift+ArrowRight")
    expect(page.locator("#app-status")).to_have_text("Note position saved.")
    assert api_state["lists"][0]["position"] == {"x": 74, "y": 24}
    handle.press("Shift+ArrowLeft")
    expect(page.locator('[data-list-id="list-1"]')).to_have_css("left", "24px")
    expect(handle).to_be_enabled()
    handle.press("Shift+ArrowLeft")
    expect(page.locator('[data-list-id="list-1"]')).to_have_css("left", "0px")
    expect(handle).to_be_enabled()
    assert api_state["lists"][0]["position"]["x"] == 0


def test_home_empty_state(frontend_page, api_state):
    api_state["boards"].clear()
    page = frontend_page
    page.locator("#btn-goto-login").click()
    page.locator("#login-email").fill("alex@example.com")
    page.locator("#login-password").fill("password")
    page.locator("#form-login").get_by_role("button", name="enter", exact=True).click()
    expect(page.locator("#home-empty")).to_be_visible()
    expect(page.locator("#board-cards .board-card")).to_have_count(0)
    expect(page.locator("#form-board")).to_be_visible()
    page.get_by_role("button", name="Alex", exact=True).click()
    expect(page.locator("#account-boards li")).to_have_count(0)
    expect(page.locator("#account-boards-empty")).to_be_visible()


def open_messages(page):
    panel = page.locator('[data-messages-list-id="list-1"]')
    panel.locator("summary").click()
    expect(panel.locator('[data-message-id="message-1"]')).to_be_visible()
    return panel


def test_messages_create_reply_edit_delete_and_refresh(frontend_page, api_state):
    page = frontend_page
    sign_in(page)
    assert not any("/messages" in path for _, path, _, _ in api_state["requests"])
    panel = open_messages(page)
    original = panel.locator('[data-message-id="message-1"]')
    original.get_by_role("button", name="Reply", exact=True).click()
    expect(panel.locator("form > .message-reply")).to_contain_text("Hello everyone")
    panel.get_by_label("New message", exact=True).fill("  Thanks 🌍\n  ")
    panel.get_by_role("button", name="Send message", exact=True).click()
    reply = panel.locator('[data-message-id="message-2"]')
    expect(reply.locator(".message-text")).to_have_text("  Thanks 🌍\n  ")
    assert api_state["messages"][-1]["replyTo"] == "message-1"
    assert api_state["messages"][-1]["message"] == "  Thanks 🌍\n  "
    expect(panel.get_by_label("New message", exact=True)).to_have_value("")
    reply.get_by_role("button", name="Edit message", exact=True).click()
    reply.get_by_label("Edit message text", exact=True).fill("Changed reply")
    reply.get_by_role("button", name="Save message", exact=True).click()
    expect(reply.locator(".message-text")).to_have_text("Changed reply")
    page.once("dialog", lambda dialog: dialog.dismiss())
    original.get_by_role("button", name="Delete message", exact=True).click()
    expect(original.locator(".message-text")).to_have_text("Hello everyone")
    page.once("dialog", lambda dialog: dialog.accept())
    original.get_by_role("button", name="Delete message", exact=True).click()
    expect(original.locator(".message-text")).to_have_text("message deleted")
    expect(original).to_contain_text("DELETED-USER")
    expect(original.get_by_role("button", name="Edit message")).to_have_count(0)
    expect(original.get_by_role("button", name="Delete message")).to_have_count(0)
    expect(reply.locator(".message-reply")).to_have_text("Reply to deleted message")
    panel.get_by_role("button", name="Refresh messages", exact=True).click()
    expect(reply.locator(".message-text")).to_have_text("Changed reply")
    expect(panel.locator(".message")).to_have_count(2)


def test_message_validation_and_failed_writes_preserve_drafts(frontend_page, api_state):
    page = frontend_page
    sign_in(page)
    panel = open_messages(page)
    text = panel.get_by_label("New message", exact=True)
    send = panel.get_by_role("button", name="Send message", exact=True)
    for invalid in [" \t\n", "x" * 5001]:
        text.fill(invalid)
        send.click()
        assert not text.evaluate("node => node.checkValidity()")
    assert not any(
        method == "POST" and "/messages/" in path
        for method, path, _, _ in api_state["requests"]
    )
    api_state["fail_message_write"] = True
    text.fill("Keep my draft")
    send.click()
    expect(panel.get_by_role("alert")).to_have_text("Cannot save message.")
    expect(text).to_have_value("Keep my draft")
    expect(send).to_be_enabled()
    row = panel.locator('[data-message-id="message-1"]')
    row.get_by_role("button", name="Edit message", exact=True).click()
    row.get_by_label("Edit message text", exact=True).fill("Unsent edit")
    row.get_by_role("button", name="Save message", exact=True).click()
    expect(row.get_by_label("Edit message text", exact=True)).to_have_value(
        "Unsent edit"
    )
    expect(row.locator(".message-text")).to_have_text("Hello everyone")
    page.once("dialog", lambda dialog: dialog.accept())
    row.get_by_role("button", name="Delete message", exact=True).click()
    expect(panel.get_by_role("alert")).to_have_text("Cannot save message.")
    expect(row.locator(".message-text")).to_have_text("Hello everyone")
    api_state["fail_message_write"] = False
    send.click()
    expect(panel.locator('[data-message-id="message-2"]')).to_contain_text(
        "Keep my draft"
    )


def test_message_pagination_preserves_order_and_deduplicates_local_posts(
    frontend_page, api_state
):
    template = api_state["messages"][0]
    api_state["messages"] = [
        {
            **template,
            "id": "message-1" if index == 0 else f"old-{index:03}",
            "message": f"History {index}",
        }
        for index in range(51)
    ]
    page = frontend_page
    sign_in(page)
    panel = open_messages(page)
    expect(panel.locator(".message")).to_have_count(50)
    panel.get_by_label("New message", exact=True).fill("Newest")
    panel.get_by_role("button", name="Send message", exact=True).click()
    expect(panel.locator(".message")).to_have_count(51)
    api_state["fail_message_read"] = True
    panel.get_by_role("button", name="Load more messages", exact=True).click()
    expect(panel.get_by_role("alert")).to_have_text("Cannot load messages.")
    expect(panel.locator(".message")).to_have_count(51)
    api_state["fail_message_read"] = False
    panel.get_by_role("button", name="Load more messages", exact=True).click()
    expect(panel.locator(".message")).to_have_count(52)
    expect(panel.locator(".message-text").last).to_have_text("Newest")
    expect(panel.get_by_role("button", name="Load more messages")).not_to_be_visible()
    assert (
        len(
            set(
                panel.locator(".message").evaluate_all(
                    "nodes => nodes.map(node => node.dataset.messageId)"
                )
            )
        )
        == 52
    )


def test_members_can_message_without_task_ownership_and_content_is_safe(
    frontend_page, api_state
):
    api_state["boards"][0]["createdBy"] = "user-2"
    api_state["lists"][0]["ownerID"] = "user-2"
    api_state["messages"][0].update(
        {
            "userID": "user-2",
            "author": "<img src=x onerror=alert(1)>",
            "message": "<script>alert(1)</script>",
        }
    )
    page = frontend_page
    sign_in(page)
    panel = open_messages(page)
    expect(panel).to_contain_text("<script>alert(1)</script>")
    expect(panel.locator("script, img")).to_have_count(0)
    expect(panel.get_by_role("button", name="Edit message")).to_have_count(0)
    expect(panel.get_by_role("button", name="Delete message")).to_have_count(0)
    panel.get_by_role("button", name="Reply", exact=True).click()
    panel.get_by_role("button", name="Cancel reply", exact=True).click()
    panel.get_by_label("New message", exact=True).fill("Member message")
    panel.get_by_role("button", name="Send message", exact=True).click()
    own = panel.locator('[data-message-id="message-2"]')
    expect(own.get_by_role("button", name="Edit message", exact=True)).to_be_visible()
    assert api_state["messages"][-1]["replyTo"] is None


def test_message_loading_failure_retry_and_token_renewal(frontend_page, api_state):
    api_state["fail_message_read"] = True
    page = frontend_page
    sign_in(page)
    panel = page.locator('[data-messages-list-id="list-1"]')
    panel.locator("summary").click()
    expect(panel.get_by_role("alert")).to_have_text("Cannot load messages.")
    api_state["fail_message_read"] = False
    api_state["expire_messages"] = True
    before = api_state["refreshes"]
    panel.get_by_role("button", name="Refresh messages", exact=True).click()
    expect(panel.locator('[data-message-id="message-1"]')).to_be_visible()
    expect(panel.get_by_role("alert")).not_to_be_visible()
    assert api_state["refreshes"] == before + 1


def test_empty_messages_accept_maximum_unicode_length(frontend_page, api_state):
    api_state["messages"].clear()
    page = frontend_page
    sign_in(page)
    panel = page.locator('[data-messages-list-id="list-1"]')
    panel.locator("summary").click()
    expect(panel.get_by_role("status")).to_contain_text("No messages yet")
    text = panel.get_by_label("New message", exact=True)
    text.fill("🌍" * 5000)
    assert text.evaluate("node => node.checkValidity()")
    panel.get_by_role("button", name="Send message", exact=True).click()
    expect(panel.get_by_role("status")).to_have_text("Message sent.")
    assert api_state["messages"][0]["message"] == "🌍" * 5000
    expect(panel.get_by_role("button", name="Load more messages")).not_to_be_visible()


def test_late_message_response_cannot_repopulate_a_departed_board(frontend_page):
    page = frontend_page
    sign_in(page)
    pending = []
    page.route(
        "**/api/v1/lists/list-1/messages/?*", lambda route: pending.append(route)
    )
    panel = page.locator('[data-messages-list-id="list-1"]')
    panel.locator("summary").click()
    expect(panel.get_by_role("status")).to_have_text("Loading messages…")
    page.get_by_role("link", name="Home", exact=True).click()
    expect(page.locator("#home-page")).to_be_visible()
    assert len(pending) == 1
    with page.expect_response(lambda response: "/messages/" in response.url):
        pending[0].fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"items": [], "nextCursor": None}),
        )
    expect(page.locator(".messages-panel")).to_have_count(0)
    expect(page.locator("#app-error")).not_to_be_visible()
