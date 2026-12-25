"""FastAPI application entrypoint for ChatBI Assistant."""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.core.errors import ServiceUnavailableError, register_exception_handlers
from app.core.logging import configure_logging, set_request_id
from app.db.session import check_db_ready, dispose_db, init_db
from app.modules.audit.router import router as audit_router
from app.modules.auth.router import router as auth_router
from app.modules.datasources.router import router as datasources_router
from app.modules.explorer.router import router as explorer_router
from app.modules.files.router import router as files_router

logger = logging.getLogger("app.main")

REQUEST_ID_HEADER = "X-Request-ID"


class HealthResponse(BaseModel):
    status: str = "ok"
    service: str


class ReadyResponse(BaseModel):
    status: str = "ready"
    database: str = "ok"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    configure_logging(settings.log_level)
    if settings.app_env != "test":
        init_db(settings)
    logger.info(
        "Application starting",
        extra={"env": settings.app_env, "api_prefix": settings.api_v1_prefix},
    )
    yield
    if settings.app_env != "test":
        await dispose_db()
    logger.info("Application stopped")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure a FastAPI application instance."""
    cfg = settings or get_settings()

    app = FastAPI(
        title="ChatBI Assistant API",
        version="0.1.0",
        docs_url="/docs" if cfg.docs_enabled else None,
        redoc_url="/redoc" if cfg.docs_enabled else None,
        openapi_url="/openapi.json" if cfg.docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.settings = cfg

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[REQUEST_ID_HEADER],
    )

    @app.middleware("http")
    async def request_id_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        incoming_id = request.headers.get(REQUEST_ID_HEADER, "").strip()
        request_id = incoming_id[:64] if incoming_id else uuid.uuid4().hex
        set_request_id(request_id)
        request.state.request_id = request_id

        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = request_id
        return response

    register_exception_handlers(app)

    @app.get("/health", response_model=HealthResponse, tags=["probes"])
    async def health() -> HealthResponse:
        return HealthResponse(status="ok", service=cfg.app_name)

    @app.get("/ready", response_model=ReadyResponse, tags=["probes"])
    async def ready() -> ReadyResponse:
        try:
            ok = await check_db_ready()
        except Exception as exc:
            logger.warning("Readiness probe DB check failed: %s", type(exc).__name__)
            raise ServiceUnavailableError(
                "Primary database is not ready",
                code="DB_NOT_READY",
            ) from exc
        if not ok:
            raise ServiceUnavailableError("Primary database check returned unexpected result")
        return ReadyResponse(status="ready", database="ok")

    app.include_router(auth_router, prefix=cfg.api_v1_prefix)
    app.include_router(datasources_router, prefix=cfg.api_v1_prefix)
    app.include_router(explorer_router, prefix=cfg.api_v1_prefix)
    app.include_router(files_router, prefix=cfg.api_v1_prefix)
    app.include_router(audit_router, prefix=cfg.api_v1_prefix)
    return app


app = create_app()
