"""Cross-instance regression tests for the MongoDB-backed shared abuse limiter.

Correctness across workers is proven with *separately constructed* limiter
instances, and apps with separate Mongo clients, that share only the database.
No in-process dict stands in for the shared store. Expiry never relies on long
sleeps: persisted event dates are shifted into the past instead.

CONTRACT:
  * ``app.core.abuse.SharedAttemptLimiter(database, window=60)``
  * async ``check(keys, limits)``, ``login(ip, email, account_limit, ip_limit)``
    and ``registration(ip, limit)`` raising ``AuthError(429, "too_many_attempts")``
    with ``retry_after`` seconds; the whole multi-key decision is one
    majority-written transaction, so a denial charges nothing.
  * ``abuse_attempts`` stores opaque bucket documents: ``events``, ``admitted``,
    ``now`` and ``expiresAt`` (server time) with a TTL index on ``expiresAt``.
  * Transient conflicts are retried three times, then ``AuthError(503,
    "database_busy")`` (nothing charged, safe to retry). An unknown commit is
    ``AuthError(503, "operation_outcome_unknown")`` and must NEVER be replayed.
  * ``create_app(..., abuse_limiter=...)`` injects a limiter.
  * backend failures propagate (PyMongoError or AuthError 503): fail closed.

Concurrent scenarios may settle only ``database_busy`` with a bounded number of
retries. A 503 is never counted as an admission and quotas are never loosened.
"""

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from app.core.config import Settings
from app.core.setup_db import setup_database
from app.main import create_app
from app.services.auth import AuthError
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

from tests.conftest import _mongo_tls_options
from tests.support.auth import PASSWORD

pytestmark = pytest.mark.integration

WINDOW = 60


def _uri():
    uri = os.environ.get("TEST_MONGODB_URI") or dotenv_values(
        Path(__file__).resolve().parents[2] / ".env"
    ).get("TEST_MONGODB_URI")
    if not uri:
        pytest.skip("Set TEST_MONGODB_URI to a disposable MongoDB replica set")
    return uri


def _client(uri):
    return AsyncMongoClient(
        uri,
        tz_aware=True,
        serverSelectionTimeoutMS=5000,
        **_mongo_tls_options(uri),
    )


def _limiter(database, window=WINDOW):
    from app.core.abuse import SharedAttemptLimiter

    return SharedAttemptLimiter(database, window=window)


def run_shared(scenario):
    """Run scenario(database) against a fresh disposable database, then drop it."""

    async def main():
        client = _client(_uri())
        database = client[f"hearth_limit_{uuid4().hex[:24]}"]
        try:
            await setup_database(database)
            return await scenario(database)
        finally:
            await client.drop_database(database.name)
            await client.close()

    return asyncio.run(main())


async def _outcome(call):
    try:
        await call
    except AuthError as error:
        if error.status != 429:
            raise
        assert error.status == 429 and error.code == "too_many_attempts"
        assert error.retry_after >= 1
        return error
    return None


SETTLE_ATTEMPTS = 8


async def _settled(make_call):
    """Like ``_outcome`` but retries a bounded number of ``database_busy`` results.

    ``make_call`` builds a fresh awaitable per attempt. Only ``database_busy``
    (nothing was charged) is retried; ``operation_outcome_unknown`` may have
    committed, so replaying it would corrupt the quota and fails the test.
    """
    for _ in range(SETTLE_ATTEMPTS):
        try:
            return await _outcome(make_call())
        except AuthError as error:
            assert (error.status, error.code) != (
                503,
                "operation_outcome_unknown",
            ), "unknown outcomes must never be replayed or counted"
            assert (error.status, error.code) == (503, "database_busy")
            await asyncio.sleep(0.01)
    pytest.fail("limiter stayed database_busy beyond the bounded retries")


async def _charged(database):
    """Total events persisted across every bucket (one per charged key)."""
    total = 0
    async for row in database.abuse_attempts.find({}):
        total += len(row.get("events", ()))
    return total


async def _age(database, seconds):
    """Move every persisted event date back in time without sleeping."""

    def shift(value):
        if isinstance(value, datetime):
            return value - timedelta(seconds=seconds)
        if isinstance(value, list):
            return [shift(item) for item in value]
        if isinstance(value, dict):
            return {key: shift(item) for key, item in value.items()}
        return value

    async for row in database.abuse_attempts.find({}):
        changed = {k: shift(v) for k, v in row.items() if k != "_id"}
        await database.abuse_attempts.replace_one({"_id": row["_id"]}, changed)


def test_quota_is_shared_by_separately_constructed_limiters():
    async def scenario(database):
        first, second = _limiter(database), _limiter(database)
        assert first is not second
        await first.registration("192.0.2.1", limit=3)
        await second.registration("192.0.2.1", limit=3)
        await first.registration("192.0.2.1", limit=3)
        denied = await _outcome(second.registration("192.0.2.1", limit=3))
        assert denied is not None and 1 <= denied.retry_after <= WINDOW
        # Another address has its own budget in the same shared store.
        await second.registration("192.0.2.2", limit=3)

    run_shared(scenario)


def test_account_quota_spans_addresses_and_ip_quota_spans_accounts():
    async def scenario(database):
        first, second = _limiter(database), _limiter(database)
        # Same account (case/space-insensitive) from distinct IPs and instances.
        await first.login("192.0.2.1", "Alice@Example.com", 2, 100)
        await second.login("192.0.2.2", " alice@example.com ", 2, 100)
        assert await _outcome(first.login("192.0.2.3", "ALICE@example.com", 2, 100))
        # One IP across many accounts hits the per-IP ceiling.
        await first.login("198.51.100.1", "a@example.com", 20, 2)
        await second.login("198.51.100.1", "b@example.com", 20, 2)
        assert await _outcome(first.login("198.51.100.1", "c@example.com", 20, 2))

    run_shared(scenario)


def test_concurrent_checks_across_instances_admit_exactly_the_limit():
    async def scenario(database):
        limiters = [_limiter(database) for _ in range(4)]
        results = await asyncio.gather(
            *(
                _settled(lambda i=i: limiters[i % 4].check(("burst:key",), (7,)))
                for i in range(40)
            )
        )
        assert sum(result is None for result in results) == 7
        assert sum(result is not None for result in results) == 33
        assert await _charged(database) == 7

    run_shared(scenario)


def test_multi_key_denial_is_atomic_and_consumes_no_other_key():
    async def scenario(database):
        first, second = _limiter(database), _limiter(database)
        await first.check(("shared", "other"), (1, 2))
        assert await _outcome(second.check(("shared", "other"), (1, 2)))
        # The denied call must not have charged "other": exactly one slot is left.
        await second.check(("other",), (2,))
        assert await _outcome(first.check(("other",), (2,)))

    run_shared(scenario)


def test_concurrent_multi_key_checks_never_charge_a_denied_key():
    async def scenario(database):
        limiters = [_limiter(database) for _ in range(3)]
        results = await asyncio.gather(
            *(
                _settled(
                    lambda i=i: limiters[i % 3].check(("shared", f"own:{i}"), (3, 1))
                )
                for i in range(24)
            )
        )
        admitted = [i for i, result in enumerate(results) if result is None]
        assert len(admitted) == 3
        # Two charged keys per admission and nothing for any denial.
        assert await _charged(database) == 3 * 2
        # Every denied request left its own key untouched; admitted ones used it.
        for i, result in enumerate(results):
            probe = await _settled(lambda i=i: limiters[0].check((f"own:{i}",), (1,)))
            assert (probe is not None) == (result is None)

    run_shared(scenario)


def test_events_are_opaque_server_dated_and_ttl_indexed():
    async def scenario(database):
        await _limiter(database).login("192.0.2.77", "private.person@example.com", 5, 5)
        rows = await database.abuse_attempts.find({}).to_list(length=None)
        assert rows
        dump = repr(rows).casefold()
        for secret in ("192.0.2.77", "private.person", "example.com"):
            assert secret not in dump
        for row in rows:
            # Bucket documents carry only server-dated, opaque bookkeeping.
            assert {"events", "admitted", "now", "expiresAt"} <= set(row)
            assert isinstance(row["expiresAt"], datetime)
            assert isinstance(row["now"], datetime)
            assert row["expiresAt"] > row["now"]
        indexes = await database.abuse_attempts.index_information()
        assert any(
            info.get("expireAfterSeconds") is not None
            and [name for name, _ in info["key"]] == ["expiresAt"]
            for info in indexes.values()
        )

    run_shared(scenario)


def test_retry_after_shrinks_and_events_expire_without_sleeping():
    async def scenario(database):
        limiter = _limiter(database)
        await limiter.registration("203.0.113.5", limit=1)
        before = await _outcome(limiter.registration("203.0.113.5", limit=1))
        assert before is not None and 1 <= before.retry_after <= WINDOW

        await _age(database, 30)
        later = await _outcome(limiter.registration("203.0.113.5", limit=1))
        assert later is not None and later.retry_after <= before.retry_after
        assert later.retry_after <= WINDOW - 29

        # Past the window the limiter itself ignores stale rows (TTL may lag).
        await _age(database, WINDOW)
        await limiter.registration("203.0.113.5", limit=1)

    run_shared(scenario)


def test_backend_failure_fails_closed_without_local_fallback():
    async def scenario():
        client = AsyncMongoClient(
            "mongodb://127.0.0.1:1", serverSelectionTimeoutMS=200, tz_aware=True
        )
        try:
            limiter = _limiter(client.unreachable)
            for _ in range(3):
                # A local fallback would admit these; failing closed never does.
                with pytest.raises((PyMongoError, AuthError)) as error:
                    await limiter.registration("192.0.2.1", limit=100)
                if isinstance(error.value, AuthError):
                    assert error.value.status in (429, 503)
        finally:
            await client.close()

    asyncio.run(scenario())  # needs no live server: the store is unreachable


def test_failing_limiter_blocks_registration_before_any_account_work():
    class Broken:
        async def check(self, *args, **kwargs):
            raise PyMongoError("limiter store unavailable")

        login = registration = check

    settings = Settings(
        _env_file=None,
        AUTH_SIGNING_SECRET=SecretStr("a" * 48),
        AUTH_ALLOWED_ORIGINS=["https://app.example.com"],
    )
    app = create_app(
        settings, MagicMock(), initialize_database=False, abuse_limiter=Broken()
    )
    app.state.auth_service = AsyncMock()
    app.state.account_service = AsyncMock()
    with TestClient(app, base_url="https://api.example.com") as http:
        result = http.post(
            "/api/v1/users",
            headers={"Origin": "https://app.example.com"},
            json={"email": "new@example.com", "password": PASSWORD},
        )
    assert result.status_code in (429, 503)
    assert not app.state.auth_service.mock_calls
    assert not app.state.account_service.mock_calls


def _two_apps(**overrides):
    """Two apps with separate Mongo clients and limiter instances, one database."""
    uri = _uri()
    name = f"hearth_limit_{uuid4().hex[:24]}"
    settings = Settings(
        _env_file=None,
        AUTH_SIGNING_SECRET=SecretStr("a" * 48),
        AUTH_ALLOWED_ORIGINS=["https://app.example.com"],
        AUTH_PASSWORD_WORK_CAPACITY=8,
        **overrides,
    )
    clients = [_client(uri), _client(uri)]
    databases = [client[name] for client in clients]
    apps = [
        create_app(
            settings,
            database,
            run_migrations=index == 0,
            abuse_limiter=_limiter(database, settings.AUTH_ABUSE_WINDOW_SECONDS),
        )
        for index, database in enumerate(databases)
    ]
    return clients, databases, apps


def test_http_quota_is_shared_by_two_apps_and_returns_retry_after():
    clients, databases, apps = _two_apps(AUTH_LOGIN_ACCOUNT_LIMIT=2)
    headers = {"Origin": "https://app.example.com", "X-Forwarded-For": "203.0.113.9"}
    body = {"email": "ghost@example.com", "password": PASSWORD}
    with TestClient(apps[0], base_url="https://api.example.com") as first:
        with TestClient(apps[1], base_url="https://api.example.com") as second:
            try:
                codes = []
                for http in (first, second, first):
                    codes.append(
                        http.post("/api/v1/auth/login", headers=headers, json=body)
                    )
                assert [r.status_code for r in codes[:2]] == [401, 401]
                assert codes[2].status_code == 429
                assert int(codes[2].headers["retry-after"]) >= 1
                assert codes[2].json()["error"]["code"] == "too_many_attempts"
                # The other worker enforces the same exhausted shared budget.
                last = second.post("/api/v1/auth/login", headers=headers, json=body)
                assert last.status_code == 429
            finally:
                first.portal.call(clients[0].drop_database, databases[0].name)


def test_http_concurrent_login_budget_spans_workers_exactly():
    # Unknown-account logins do no account writes, so every non-429 outcome is
    # a genuine admission (401) and a limiter 503 can be told apart and retried.
    clients, databases, apps = _two_apps(AUTH_LOGIN_ACCOUNT_LIMIT=3)
    headers = {"Origin": "https://app.example.com", "X-Forwarded-For": "203.0.113.20"}
    body = {"email": "ghost@example.com", "password": PASSWORD}
    with TestClient(apps[0], base_url="https://api.example.com") as first:
        with TestClient(apps[1], base_url="https://api.example.com") as second:
            try:

                def attempt(index):
                    http = (first, second)[index % 2]
                    for _ in range(SETTLE_ATTEMPTS):
                        response = http.post(
                            "/api/v1/auth/login", headers=headers, json=body
                        )
                        if response.status_code != 503:
                            return response.status_code
                        code = response.json()["error"]["code"]
                        # Only an uncharged conflict may be retried, never an
                        # unknown outcome.
                        assert code == "database_busy", code
                    pytest.fail("login stayed database_busy beyond bounded retries")

                with ThreadPoolExecutor(max_workers=8) as pool:
                    codes = list(pool.map(attempt, range(10)))
                assert codes.count(401) == 3
                assert codes.count(429) == 7
            finally:
                first.portal.call(clients[0].drop_database, databases[0].name)
