"""Sanitized request correlation and structured application logging."""

import json
import logging
import re
import time
from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import NoMatchFound

REQUEST_ID_PATTERN = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_SAFE_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
_LOGGER_NAME = "hearth.observability"


class _JsonFormatter(logging.Formatter):
    def format(self, record):
        fields = getattr(record, "event_fields", {})
        return json.dumps({"event": record.msg, **fields}, separators=(",", ":"))


def get_logger():
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not any(
        getattr(handler, "_hearth_observability", False) for handler in logger.handlers
    ):
        handler = logging.StreamHandler()
        handler.setFormatter(_JsonFormatter())
        handler._hearth_observability = True
        logger.addHandler(handler)
    return logger


def _log(level, event, **fields):
    get_logger().log(level, event, extra={"event_fields": fields})


def _request_id(scope):
    supplied = dict(scope.get("headers", ())).get(b"x-request-id", b"")
    try:
        value = supplied.decode("ascii")
    except UnicodeDecodeError:
        value = ""
    return value if REQUEST_ID_PATTERN.fullmatch(value) else uuid4().hex


def _route_template(request):
    route = request.scope.get("route")
    if route is None:
        return "unmatched"
    # Included routers may expose a relative route.path; resolve the full route
    # using constant placeholders so no path parameter values enter logs.
    try:
        placeholders = {key: "{" + key + "}" for key in request.path_params}
        return str(request.app.url_path_for(route.name, **placeholders))
    except (NoMatchFound, ValueError, TypeError, AssertionError):
        return getattr(route, "path_format", getattr(route, "path", "unmatched"))


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """Log safe request metadata and attach a validated correlation ID."""

    async def dispatch(self, request: Request, call_next):
        request_id = _request_id(request.scope)
        request.state.request_id = request_id
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
        except Exception as exc:
            _log(
                logging.ERROR,
                "http_unhandled_exception",
                request_id=request_id,
                exception_type=type(exc).__name__,
            )
            response = JSONResponse(
                {
                    "error": {
                        "code": "internal_error",
                        "message": "Service temporarily unavailable.",
                    }
                },
                status_code=500,
                headers={"Cache-Control": "no-store"},
            )
        response.headers["X-Request-ID"] = request_id
        route_template = _route_template(request)
        _log(
            logging.INFO,
            "http_request",
            request_id=request_id,
            method=request.method.upper()
            if request.method.upper() in _SAFE_METHODS
            else "OTHER",
            route=route_template,
            status=status_code,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return response


def log_database_error(request: Request, exc: Exception):
    """Log a database failure without including exception text or request data."""
    _log(
        logging.ERROR,
        "database_error",
        request_id=getattr(request.state, "request_id", "unknown"),
        exception_type=type(exc).__name__,
        code="database_unavailable",
    )
