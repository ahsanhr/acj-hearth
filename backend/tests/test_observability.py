import io
import json
import logging

from app.core.observability import (
    REQUEST_ID_PATTERN,
    RequestLoggingMiddleware,
    _JsonFormatter,
    get_logger,
    log_database_error,
)
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient


def _capture_logs():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(_JsonFormatter())
    logger = get_logger()
    logger.addHandler(handler)
    return logger, handler, stream


def test_request_id_and_structured_route_logging_are_sanitized():
    logger, handler, stream = _capture_logs()
    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)

    @app.get("/records/{record_id}")
    async def record(record_id: str):
        return {"ok": True}

    try:
        with TestClient(app) as client:
            response = client.get(
                "/records/secret-record?token=query-secret",
                headers={"X-Request-ID": "valid.trace-1"},
            )
        assert response.status_code == 200
        assert response.headers["X-Request-ID"] == "valid.trace-1"
        event = json.loads(stream.getvalue().splitlines()[-1])
        assert event == {
            "event": "http_request",
            "request_id": "valid.trace-1",
            "method": "GET",
            "route": "/records/{record_id}",
            "status": 200,
            "duration_ms": event["duration_ms"],
        }
        assert "secret-record" not in stream.getvalue()
        assert "query-secret" not in stream.getvalue()
    finally:
        logger.removeHandler(handler)


def test_invalid_request_id_is_replaced_and_unhandled_error_is_redacted():
    logger, handler, stream = _capture_logs()
    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)

    @app.get("/fail/{item}")
    async def fail(item: str):
        raise RuntimeError("password=private-value")

    try:
        with TestClient(app) as client:
            response = client.get(
                "/fail/private-path-value?auth=private-query",
                headers={"X-Request-ID": "bad id\r\nsecret"},
            )
        assert response.status_code == 500
        assert response.json() == {
            "error": {
                "code": "internal_error",
                "message": "Service temporarily unavailable.",
            }
        }
        request_id = response.headers["X-Request-ID"]
        assert REQUEST_ID_PATTERN.fullmatch(request_id)
        logged = stream.getvalue()
        assert "private-value" not in logged
        assert "private-path-value" not in logged
        assert "private-query" not in logged
        assert request_id in logged
    finally:
        logger.removeHandler(handler)


def test_database_error_helper_omits_exception_text():
    logger, handler, stream = _capture_logs()
    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)

    @app.get("/database")
    async def database_error(request: Request):
        log_database_error(request, RuntimeError("mongodb://user:secret@host"))
        return {"ok": True}

    try:
        with TestClient(app) as client:
            response = client.get("/database", headers={"X-Request-ID": "db-check"})
        assert response.status_code == 200
        logged = stream.getvalue()
        assert "database_error" in logged
        assert "RuntimeError" in logged
        assert "secret" not in logged
        assert "mongodb://" not in logged
    finally:
        logger.removeHandler(handler)


def test_included_router_logs_full_template_without_parameter_values():
    logger, handler, stream = _capture_logs()
    app = FastAPI()
    child = APIRouter()

    @child.get("/items/{item_id}")
    async def included_item(item_id: str):
        return {"ok": True}

    app.include_router(child, prefix="/api/v1")
    app.add_middleware(RequestLoggingMiddleware)
    try:
        with TestClient(app) as client:
            response = client.get("/api/v1/items/private-item")
        assert response.status_code == 200
        event = json.loads(stream.getvalue().splitlines()[-1])
        assert event["route"] == "/api/v1/items/{item_id}"
        assert "private-item" not in stream.getvalue()
    finally:
        logger.removeHandler(handler)
