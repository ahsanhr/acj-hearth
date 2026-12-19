"""Service decisions around authentication and account persistence failures."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from app.core.abuse import PasswordWorkGate
from app.services.auth import AuthError, AuthService
from app.services.user import AccountService
from bson import ObjectId
from pymongo.errors import DuplicateKeyError


def test_login_normalizes_email_and_rejects_invalid_password(monkeypatch):
    user = {
        "_id": ObjectId(),
        "auth_version": 2,
        "password_hash": "stored-hash",
    }
    users = SimpleNamespace(find_one=AsyncMock(return_value=user))
    db = SimpleNamespace(users=users, sessions=AsyncMock())
    service = AuthService(db)
    monkeypatch.setattr("app.services.auth.verify_password", lambda *_: False)

    with pytest.raises(AuthError) as error:
        asyncio.run(service.login(" Alice@Example.com ", "wrong"))

    assert error.value.code == "invalid_credentials"
    users.find_one.assert_awaited_once_with(
        {"email": "alice@example.com", "disabled": False}
    )
    db.sessions.insert_one.assert_not_awaited()


def test_login_creates_session_after_password_verification(monkeypatch):
    user = {
        "_id": ObjectId(),
        "auth_version": 2,
        "password_hash": "stored-hash",
    }
    users = SimpleNamespace(find_one=AsyncMock(return_value=user))
    sessions = SimpleNamespace(
        delete_many=AsyncMock(),
        insert_one=AsyncMock(),
        find=Mock(),
    )
    cursor = Mock()
    cursor.sort.return_value = cursor
    cursor.to_list = AsyncMock(return_value=[])
    sessions.find.return_value = cursor
    db = SimpleNamespace(users=users, sessions=sessions)
    service = AuthService(db)
    monkeypatch.setattr("app.services.auth.verify_password", lambda *_: True)
    service.touch_user = AsyncMock(return_value=user)

    async def run_transaction(operation):
        return await operation(object())

    service.transaction = run_transaction
    session, raw_token = asyncio.run(service.login("ALICE@example.com", "secret"))

    assert session["user_id"] == user["_id"]
    assert session["refresh_token_hash"]
    assert session["refresh_token_hash"] != raw_token
    sessions.insert_one.assert_awaited_once()
    service.touch_user.assert_awaited_once()


def test_account_create_maps_duplicate_email_to_conflict(monkeypatch):
    users = SimpleNamespace(
        with_options=Mock(),
        insert_one=AsyncMock(side_effect=DuplicateKeyError("duplicate")),
    )
    users.with_options.return_value = users
    auth = SimpleNamespace(password_work=PasswordWorkGate())
    service = AccountService(
        SimpleNamespace(users=users, sessions=AsyncMock()), auth=auth
    )
    monkeypatch.setattr(
        "app.services.user.hash_password", lambda _: "$argon2id$test-hash"
    )

    with pytest.raises(AuthError) as error:
        asyncio.run(service.create(" Alice@Example.com ", "valid-password"))

    assert error.value.status == 409
    assert error.value.code == "email_exists"
    inserted = users.insert_one.await_args.args[0]
    assert inserted["email"] == "alice@example.com"
    assert inserted["password_hash"] == "$argon2id$test-hash"
