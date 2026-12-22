import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import certifi
import pytest
from app.core.config import Settings
from app.main import create_app
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pymongo import AsyncMongoClient


def pytest_collection_modifyitems(items):
    """Keep real-database scenarios out of the default mocked test run."""
    integration_fixtures = {"api", "account", "account_graph", "conversation"}
    for item in items:
        uses_real_database = integration_fixtures.intersection(item.fixturenames)
        if uses_real_database or item.get_closest_marker("e2e"):
            item.add_marker(pytest.mark.integration)


def _mongo_tls_options(uri: str) -> dict[str, str]:
    """Trust the system CA bundle only for MongoDB connections using TLS."""
    parsed = urlsplit(uri)
    query = parse_qs(parsed.query)
    tls_value = (query.get("tls") or query.get("ssl") or [None])[0]
    tls_enabled = (
        str(tls_value).lower() in {"true", "1"}
        if tls_value is not None
        else parsed.scheme == "mongodb+srv"
    )
    return {"tlsCAFile": certifi.where()} if tls_enabled else {}


@pytest.fixture
def auth_settings():
    return Settings(
        _env_file=None,
        AUTH_SIGNING_SECRET=SecretStr("a" * 48),
        AUTH_ALLOWED_ORIGINS=["https://app.example.com"],
        # Concurrency tests isolate transaction behavior from password backpressure.
        AUTH_PASSWORD_WORK_CAPACITY=8,
        # Integration fixtures create many accounts from one test-client IP against
        # the shared limiter. Quota behavior is covered with explicit limiters in
        # tests/auth/test_shared_limits.py, so only fixture capacity is raised here.
        AUTH_REGISTER_IP_LIMIT=1000,
        AUTH_LOGIN_IP_LIMIT=1000,
    )


@pytest.fixture
def account(api):
    from tests.support.accounts import create_account

    return create_account(*api)


@pytest.fixture
def account_graph(api, account):
    from tests.support.accounts import create_account, seed_graph

    http, db = api
    other = create_account(http, db, "bob@example.com")
    return account, other, seed_graph(http, db, account, other)


@pytest.fixture
def api(auth_settings):
    uri = os.environ.get("TEST_MONGODB_URI") or dotenv_values(
        Path(__file__).resolve().parents[1] / ".env"
    ).get("TEST_MONGODB_URI")
    if not uri:
        pytest.skip("Set TEST_MONGODB_URI to a disposable MongoDB replica set")
    mongo = AsyncMongoClient(
        uri,
        tz_aware=True,
        serverSelectionTimeoutMS=5000,
        **_mongo_tls_options(uri),
    )
    # Atlas limits database names to 38 bytes; retain 96 bits of randomness.
    database = mongo[f"hearth_test_{uuid4().hex[:24]}"]
    application = create_app(auth_settings, database, run_migrations=True)
    with TestClient(application, base_url="https://api.example.com") as http:
        http.headers["Origin"] = "https://app.example.com"
        try:
            yield http, database
        finally:
            http.portal.call(mongo.drop_database, database.name)
