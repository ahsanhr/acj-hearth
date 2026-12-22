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
    users = SimpleNamespace()
    db = SimpleNamespace(users=users, sessions=AsyncMock())
    service = AuthService(db)
    find_one = AsyncMock(return_value=user)
    insert_one = AsyncMock()
    monkeypatch.setattr("app.services.auth.odm.find_one", find_one)
    monkeypatch.setattr("app.services.auth.odm.insert_one", insert_one)
    monkeypatch.setattr("app.services.auth.verify_password", lambda *_: False)

    with pytest.raises(AuthError) as error:
        asyncio.run(service.login(" Alice@Example.com ", "wrong"))

    assert error.value.code == "invalid_credentials"
    find_one.assert_awaited_once_with(
        db,
        "users",
        {"email": "alice@example.com", "disabled": False},
    )
    insert_one.assert_not_awaited()


def test_login_creates_session_after_password_verification(monkeypatch):
    user = {
        "_id": ObjectId(),
        "auth_version": 2,
        "password_hash": "stored-hash",
    }
    users = SimpleNamespace()
    sessions = SimpleNamespace(delete_many=AsyncMock())
    db = SimpleNamespace(users=users, sessions=sessions)
    service = AuthService(db)
    find_one = AsyncMock(return_value=user)
    insert_one = AsyncMock()
    find_many = AsyncMock(return_value=[])
    monkeypatch.setattr("app.services.auth.odm.find_one", find_one)
    monkeypatch.setattr("app.services.auth.odm.insert_one", insert_one)
    monkeypatch.setattr("app.services.auth.odm.find_many", find_many)
    monkeypatch.setattr("app.services.auth.verify_password", lambda *_: True)
    service.touch_user = AsyncMock(return_value=user)

    async def run_transaction(operation):
        return await operation(object())

    service.transaction = run_transaction
    session, raw_token = asyncio.run(service.login("ALICE@example.com", "secret"))

    assert session["user_id"] == user["_id"]
    assert session["refresh_token_hash"]
    assert session["refresh_token_hash"] != raw_token
    assert raw_token not in str(session)
    insert_one.assert_awaited_once_with(
        db,
        "sessions",
        insert_one.await_args.args[2],
        session=service.touch_user.await_args.args[1],
    )
    find_many.assert_awaited_once()
    service.touch_user.assert_awaited_once()


def test_authenticate_loads_session_and_enabled_user_through_odm(monkeypatch):
    user_id = ObjectId()
    user = {"_id": user_id, "disabled": False, "email": "alice@example.com"}
    session = {"session_id": "sid", "user_id": user_id}
    db = SimpleNamespace(users=object(), sessions=object())
    service = AuthService(db)
    find_one = AsyncMock(side_effect=[session, user])
    monkeypatch.setattr("app.services.auth.odm.find_one", find_one)

    result = asyncio.run(service.authenticate({"sub": str(user_id), "sid": "sid"}))

    assert result == (user, session)
    assert find_one.await_args_list[0].args[:2] == (db, "sessions")
    assert find_one.await_args_list[1].args[:2] == (db, "users")
    assert find_one.await_args_list[1].args[2] == {
        "_id": user_id,
        "disabled": False,
    }


def test_account_create_maps_duplicate_email_to_conflict(monkeypatch):
    users = SimpleNamespace(with_options=Mock())
    users.with_options.return_value = users
    insert_one = AsyncMock(side_effect=DuplicateKeyError("duplicate"))
    monkeypatch.setattr("app.services.user.odm.insert_one", insert_one)

    async def transaction(callback):
        return await callback(object())

    # Account writes also maintain the separate user_search projection, so the
    # mocked database must accept every write verb against that collection.
    user_search = SimpleNamespace(
        with_options=Mock(),
        insert_one=AsyncMock(),
        replace_one=AsyncMock(),
        update_one=AsyncMock(),
        delete_one=AsyncMock(),
    )
    user_search.with_options.return_value = user_search
    auth = SimpleNamespace(password_work=PasswordWorkGate(), transaction=transaction)
    service = AccountService(
        SimpleNamespace(users=users, user_search=user_search, sessions=AsyncMock()),
        auth=auth,
    )
    monkeypatch.setattr(
        "app.services.user.hash_password", lambda _: "$argon2id$test-hash"
    )

    with pytest.raises(AuthError) as error:
        asyncio.run(service.create(" Alice@Example.com ", "valid-password"))

    assert error.value.status == 409
    assert error.value.code == "email_exists"
    inserted = insert_one.await_args.args[2]
    assert inserted["email"] == "alice@example.com"
    assert inserted["password_hash"] == "$argon2id$test-hash"
