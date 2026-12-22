import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest
from app.core.abuse import AttemptLimiter, PasswordWorkGate
from app.core.config import Settings
from app.main import create_app
from app.services.auth import AuthError
from fastapi.testclient import TestClient
from pydantic import SecretStr


def test_login_attempts_limit_account_and_ip_with_expiry():
    now = [100.0]
    limiter = AttemptLimiter(capacity=4, window=60, clock=lambda: now[0])
    limiter.login("192.0.2.1", " Alice@Example.com ", account_limit=2, ip_limit=3)
    limiter.login("192.0.2.1", "alice@example.com", account_limit=2, ip_limit=3)
    with pytest.raises(AuthError) as error:
        limiter.login("192.0.2.1", "ALICE@example.com", account_limit=2, ip_limit=3)
    assert error.value.status == 429
    assert error.value.retry_after == 60

    now[0] += 60
    limiter.login("192.0.2.1", "alice@example.com", account_limit=2, ip_limit=3)


def test_attempt_store_fails_closed_when_capacity_has_live_keys():
    limiter = AttemptLimiter(capacity=1, window=60, clock=lambda: 10.0)
    limiter.registration("192.0.2.1", limit=2)
    with pytest.raises(AuthError) as error:
        limiter.registration("192.0.2.2", limit=2)
    assert error.value.code == "too_many_attempts"


def test_password_work_gate_rejects_when_cpu_slot_is_occupied():
    gate = PasswordWorkGate(capacity=1)
    entered, release = threading.Event(), threading.Event()

    def work():
        entered.set()
        release.wait(timeout=2)
        return "done"

    async def run():
        pending = asyncio.create_task(gate.run(work))
        assert await asyncio.to_thread(entered.wait, 1)
        with pytest.raises(AuthError) as error:
            await gate.run(lambda: "should not run")
        assert error.value.code == "password_work_busy"
        release.set()
        assert await pending == "done"

    asyncio.run(run())


def test_cancelled_password_request_keeps_slot_until_worker_finishes():
    gate = PasswordWorkGate(capacity=1)
    entered, release = threading.Event(), threading.Event()

    def work():
        entered.set()
        release.wait(timeout=2)

    async def run():
        pending = asyncio.create_task(gate.run(work))
        assert await asyncio.to_thread(entered.wait, 1)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        with pytest.raises(AuthError) as error:
            await gate.run(lambda: None)
        assert error.value.code == "password_work_busy"
        release.set()
        await asyncio.sleep(0.01)
        assert await gate.run(lambda: "available") == "available"

    asyncio.run(run())


def test_login_api_returns_retry_after_and_ignores_forwarded_ip():
    settings = Settings(
        _env_file=None,
        AUTH_SIGNING_SECRET=SecretStr("a" * 48),
        AUTH_ALLOWED_ORIGINS=["https://app.example.com"],
        AUTH_LOGIN_ACCOUNT_LIMIT=1,
    )
    # Explicit injection keeps this mocked test off the default
    # SharedAttemptLimiter; create_app adapts the synchronous AttemptLimiter.
    app = create_app(
        settings,
        MagicMock(),
        initialize_database=False,
        abuse_limiter=AttemptLimiter(window=settings.AUTH_ABUSE_WINDOW_SECONDS),
    )
    app.state.auth_service.login = AsyncMock(
        side_effect=AuthError(401, "invalid_credentials", "Invalid email or password.")
    )
    with TestClient(app, base_url="https://api.example.com") as http:
        headers = {
            "Origin": "https://app.example.com",
            "X-Forwarded-For": "203.0.113.9",
        }
        first = http.post(
            "/api/v1/auth/login",
            headers=headers,
            json={"email": "alice@example.com", "password": "valid-password"},
        )
        second = http.post(
            "/api/v1/auth/login",
            headers={**headers, "X-Forwarded-For": "198.51.100.8"},
            json={"email": "ALICE@example.com", "password": "valid-password"},
        )
    assert first.status_code == 401
    assert second.status_code == 429
    assert second.headers["retry-after"]
    assert second.json()["error"]["code"] == "too_many_attempts"
