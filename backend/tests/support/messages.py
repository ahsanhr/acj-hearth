"""Message route helpers shared by scenario-organized API tests."""


def list_path(list_id):
    return f"/api/v1/lists/{list_id}/messages/"


def message_path(message_id):
    return f"/api/v1/messages/{message_id}"
