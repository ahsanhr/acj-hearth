from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError

from app.api.v1.api import api_router
from app.api.v1.endpoints.health import router as health_router
from app.core import odm
from app.core.abuse import SharedAttemptLimiter
from app.core.config import settings as default_settings
from app.core.database import db
from app.core.observability import RequestLoggingMiddleware, log_database_error
from app.core.setup_db import setup_database, verify_database_schema
from app.services.auth import AuthError, AuthService
from app.services.user import AccountService


def create_app(
    settings=None,
    database=None,
    *,
    initialize_database=True,
    run_migrations=False,
    abuse_limiter=None,
):
    config = default_settings if settings is None else settings
    database = db if database is None else database

    @asynccontextmanager
    async def lifespan(app):
        odm_initialized = False
        try:
            config.validate_auth()
            if initialize_database:
                hello = await database.client.admin.command("hello")
                if not hello.get("setName"):
                    raise RuntimeError("Authentication requires a MongoDB replica set")
                if run_migrations:
                    await setup_database(database)
                await verify_database_schema(database)
                await odm.initialize_odm(database)
                odm_initialized = True
            yield
        finally:
            if odm_initialized:
                odm.release_odm(database)
            if initialize_database:
                await database.client.close()

    app = FastAPI(title="HEARTH API", lifespan=lifespan)
    app.state.settings = config
    app.state.database = database
    # Production always uses the shared Mongo limiter; tests inject explicitly.
    app.state.abuse_limiter = (
        SharedAttemptLimiter(database, window=config.AUTH_ABUSE_WINDOW_SECONDS)
        if abuse_limiter is None
        else abuse_limiter
    )
    app.state.auth_service = AuthService(
        database, password_work_capacity=config.AUTH_PASSWORD_WORK_CAPACITY
    )
    app.state.account_service = AccountService(database, app.state.auth_service)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.AUTH_ALLOWED_ORIGINS,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.middleware("http")
    async def prevent_auth_caching(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(
            (
                "/api/v1/auth",
                "/api/v1/users",
                "/api/v1/social",
                "/api/v1/friends",
                "/api/v1/board-invitations",
                "/api/v1/boards",
            )
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(AuthError)
    async def auth_error(request: Request, exc: AuthError):
        headers = {"Cache-Control": "no-store"}
        if exc.retry_after is not None:
            headers["Retry-After"] = str(exc.retry_after)
        if exc.status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        return JSONResponse(
            {"error": {"code": exc.code, "message": exc.message}},
            status_code=exc.status,
            headers=headers,
        )

    @app.exception_handler(PyMongoError)
    async def database_error(request: Request, exc: PyMongoError):
        log_database_error(request, exc)
        return JSONResponse(
            {
                "error": {
                    "code": "database_unavailable",
                    "message": "Service temporarily unavailable.",
                }
            },
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Neither raw inputs nor validator details belong in public errors.
        return JSONResponse(
            {
                "error": {
                    "code": "validation_error",
                    "message": "Invalid request fields.",
                }
            },
            status_code=422,
            headers={"Cache-Control": "no-store"},
        )

    app.include_router(api_router, prefix="/api/v1")
    app.include_router(health_router, prefix="/api/v1/health", tags=["health"])
    app.add_middleware(RequestLoggingMiddleware)
    return app


app = create_app()
