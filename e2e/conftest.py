"""Real browser/API/database fixtures. Never falls back to the developer database."""

import os
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

import certifi
import pytest
import uvicorn
from pydantic import SecretStr
from pymongo import AsyncMongoClient

ROOT = Path(__file__).resolve().parents[1]


def pytest_collection_modifyitems(items):
    for item in items:
        if item.path.is_relative_to(ROOT / "e2e"):
            item.add_marker(pytest.mark.fullstack)


@pytest.fixture(scope="session")
def fullstack_server():
    uri = os.environ.get("TEST_MONGODB_URI")
    if not uri:
        pytest.skip("Set TEST_MONGODB_URI to a disposable MongoDB replica set")
    # Use only TEST_MONGODB_URI. The process-wide MONGODB_URI is intentionally ignored.
    database_name = f"hearth_test_{uuid4().hex[:24]}"

    import sys

    sys.path.insert(0, str(ROOT / "backend"))
    from app.core.config import Settings
    from app.main import create_app

    tls = {"tlsCAFile": certifi.where()} if uri.startswith("mongodb+srv://") else {}
    client = AsyncMongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=10000, **tls)
    database = client[database_name]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"https://127.0.0.1:{port}"
    settings = Settings(
        _env_file=None,
        MONGODB_URI=uri,
        MONGODB_DB_NAME=database_name,
        AUTH_SIGNING_SECRET=SecretStr(os.urandom(48).hex()),
        AUTH_ALLOWED_ORIGINS=[origin],
    )
    app = create_app(settings=settings, database=database, run_migrations=True)
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory=ROOT / "frontend", html=True), name="frontend")

    with tempfile.TemporaryDirectory(prefix="hearth-e2e-") as tmp:
        cert, key = Path(tmp) / "cert.pem", Path(tmp) / "key.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(key),
                "-out",
                str(cert),
                "-days",
                "1",
                "-subj",
                "/CN=127.0.0.1",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
            ],
            check=True,
            capture_output=True,
        )
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                log_level="error",
                ssl_certfile=str(cert),
                ssl_keyfile=str(key),
            )
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 90
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("HTTPS app server did not start")
            yield origin
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            from pymongo import MongoClient

            cleanup = MongoClient(uri, serverSelectionTimeoutMS=10000, **tls)
            try:
                cleanup.drop_database(database_name)
            finally:
                cleanup.close()


@pytest.fixture
def browser_context(browser, fullstack_server):
    context = browser.new_context(ignore_https_errors=True)
    yield context
    context.close()
