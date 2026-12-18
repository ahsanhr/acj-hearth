"""Real database races; mocks cannot establish transaction isolation."""

import asyncio

import pytest
from app.services import message
from app.services.auth import AuthError

from tests.support.accounts import service_identity
from tests.support.auth import call

pytestmark = [pytest.mark.e2e, pytest.mark.regression]


@pytest.mark.parametrize("competing_operation", ["edit", "delete"])
def test_competing_writes_cannot_restore_a_deleted_message(
    conversation, competing_operation
):
    http, db, author, _, graph = conversation
    delete = getattr(message, "delete_message", None)
    assert callable(delete), "Message service must implement delete_message"
    identity = service_identity(http, db, author)
    mid = graph["deleted_message"]

    async def race():
        competing = (
            message.update_message(
                str(mid), {"message": "Racing edit"}, identity=identity, database=db
            )
            if competing_operation == "edit"
            else delete(str(mid), identity=identity, database=db)
        )
        return await asyncio.gather(
            delete(str(mid), identity=identity, database=db),
            competing,
            return_exceptions=True,
        )

    results = call(http, race)
    successes = [result for result in results if not isinstance(result, BaseException)]
    assert successes
    for result in results:
        if isinstance(result, BaseException):
            assert isinstance(result, AuthError)
            assert result.status == 409
            assert result.code == "message_deleted"
    if competing_operation == "delete":
        assert len(successes) == 1
    final = call(http, db.messages.find_one, {"_id": mid})
    assert final["deleted"] is True
    assert final["userID"] is None
    assert final["message"] == "message deleted"
