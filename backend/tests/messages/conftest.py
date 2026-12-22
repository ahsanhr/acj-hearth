import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from app.api.deps import current_identity
from app.core import odm
from app.core.abuse import AttemptLimiter
from app.core.security import utcnow
from app.main import create_app
from app.services import message
from bson import ObjectId
from fastapi.testclient import TestClient


@pytest.fixture
def message_service(monkeypatch):
    """Mock IO/authorization boundaries, not the service under test.

    Transaction execution here is just control flow; only e2e tests prove
    commit, rollback, live identity and membership behavior.
    """
    actor, list_id, message_id = ObjectId(), ObjectId(), ObjectId()
    row = {
        "_id": message_id,
        "listID": list_id,
        "userID": actor,
        "createdAt": utcnow(),
        "message": "Original",
        "deleted": False,
        "replyTo": None,
    }
    database = SimpleNamespace(messages=AsyncMock(), users=AsyncMock())
    database.users.with_options = Mock(return_value=database.users)
    database.messages.find_one.return_value = row.copy()
    database.users.find_one.return_value = {"_id": actor, "name": "Alice"}
    access = Mock(actor=AsyncMock(return_value=actor), todo_list=AsyncMock())
    tx, identity = object(), object()

    async def insert_one(database, collection, data, *, session=None):
        return await getattr(database, collection).insert_one(data, session=session)

    async def find_one(database, collection, query, *, session=None):
        return await getattr(database, collection).find_one(query, session=session)

    async def find_many(
        database, collection, query, *, sort=None, limit=None, session=None
    ):
        cursor = getattr(database, collection).find(query, session=session)
        if sort is not None:
            cursor = cursor.sort(sort)
        if limit is not None:
            cursor = cursor.limit(limit)
        return await cursor.to_list(length=limit)

    monkeypatch.setattr(odm, "insert_one", AsyncMock(side_effect=insert_one))
    monkeypatch.setattr(odm, "find_one", AsyncMock(side_effect=find_one))
    monkeypatch.setattr(odm, "find_many", AsyncMock(side_effect=find_many))

    async def transaction(operation):
        return await operation(tx)

    access.auth.transaction = AsyncMock(side_effect=transaction)
    monkeypatch.setattr(message, "ResourceAccess", Mock(return_value=access))

    def invoke(operation, target=None, changes=None, **kwargs):
        handler = getattr(message, operation, None)
        assert callable(handler), f"Message service must implement {operation}"
        args = [str(message_id if target is None else target)]
        if changes is not None:
            args.append(changes)
        return asyncio.run(
            handler(*args, identity=identity, database=database, **kwargs)
        )

    return SimpleNamespace(
        db=database,
        access=access,
        actor=actor,
        list_id=list_id,
        row=row,
        tx=tx,
        identity=identity,
        invoke=invoke,
    )


@pytest.fixture
def message_http(message_service, auth_settings):
    """Exercise HTTP validation without network access or live authentication."""
    message_service.db.sessions = AsyncMock()
    application = create_app(
        auth_settings,
        message_service.db,
        initialize_database=False,
        abuse_limiter=AttemptLimiter(),
    )
    application.dependency_overrides[current_identity] = lambda: (
        message_service.identity
    )
    with TestClient(application, base_url="https://api.example.com") as http:
        yield http


@pytest.fixture
def conversation(api, account_graph):
    """Use the disposable test database for message HTTP handlers too."""
    http, db = api
    author, member, graph = account_graph
    return http, db, author, member, graph
