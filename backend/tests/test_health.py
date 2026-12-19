from app.api.deps import get_database
from app.api.v1.endpoints.health import router
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pymongo.errors import ServerSelectionTimeoutError


class FakeDatabase:
    def __init__(self, error=None):
        self.error = error
        self.commands = []

    async def command(self, name):
        self.commands.append(name)
        if self.error:
            raise self.error
        return {"ok": 1}


def app_for(database):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/health")
    app.dependency_overrides[get_database] = lambda: database
    return app


def test_liveness_and_database_readiness():
    database = FakeDatabase()
    with TestClient(app_for(database)) as client:
        live = client.get("/api/v1/health/live")
        ready = client.get("/api/v1/health/ready")

    assert live.status_code == 200 and live.json() == {"status": "live"}
    assert ready.status_code == 200 and ready.json() == {"status": "ready"}
    assert database.commands == ["ping"]
    assert live.headers["Cache-Control"] == "no-store"
    assert ready.headers["Cache-Control"] == "no-store"


def test_readiness_returns_sanitized_unavailable_on_database_failure():
    database = FakeDatabase(ServerSelectionTimeoutError("password=secret"))
    with TestClient(app_for(database)) as client:
        response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json() == {"detail": "Database unavailable."}
    assert response.headers["Cache-Control"] == "no-store"
    assert "secret" not in response.text
    assert database.commands == ["ping"]
