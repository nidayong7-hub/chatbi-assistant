"""FastAPI application entrypoint for ChatBI Assistant."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.core.errors import ServiceUnavailableError, register_exception_handlers
from app.core.logging import configure_logging, set_request_id, set_tenant_id
from app.db.session import check_db_ready, dispose_db, init_db
from app.modules.access.router import router as access_router
from app.modules.audit.router import router as audit_router
from app.modules.auth.router import router as auth_router
from app.modules.chat.router import router as chat_router
from app.modules.dashboards.router import router as dashboard_router
from app.modules.datasources.router import router as datasources_router
from app.modules.explorer.router import router as explorer_router
from app.modules.files.router import router as files_router
from app.modules.governance.router import router as governance_router
from app.modules.semantic.router import router as semantic_router
from app.modules.tenants.router import router as tenants_router

logger = logging.getLogger("app.main")

REQUEST_ID_HEADER = "X-Request-ID"
_MULTIPART_OVERHEAD_BYTES = 2 * 1024 * 1024  # 2 MiB framing allowance


class _BodyTooLargeError(Exception):
    pass


class _UploadBodyLimitMiddleware:
    """ASGI middleware rejecting oversized upload requests BEFORE multipart parsing."""

    def __init__(self, app: Any, *, upload_path: str, max_file_mb: int) -> None:
        self.app = app
        self.upload_path = upload_path
        self.max_file_mb = max_file_mb
        self.max_body_bytes = max_file_mb * 1024 * 1024 + _MULTIPART_OVERHEAD_BYTES

    async def _send_413(self, send: Any) -> None:
        body = json.dumps(
            {
                "code": "FILE_TOO_LARGE",
                "detail": f"Upload request exceeds maximum allowed size ({self.max_file_mb} MB)",
                "request_id": uuid.uuid4().hex,
            }
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/problem+json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if (
            scope.get("type") != "http"
            or scope.get("method") != "POST"
            or scope.get("path") != self.upload_path
        ):
            await self.app(scope, receive, send)
            return

        for key, value in scope.get("headers") or []:
            if key.lower() == b"content-length":
                try:
                    if int(value) > self.max_body_bytes:
                        await self._send_413(send)
                        return
                except ValueError:
                    pass
                break

        received = 0
        response_started = False

        async def _limited_receive() -> Any:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                chunk = message.get("body", b"") or b""
                received += len(chunk)
                if received > self.max_body_bytes:
                    raise _BodyTooLargeError
            return message

        async def _tracking_send(message: Any) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, _limited_receive, _tracking_send)
        except _BodyTooLargeError:
            if not response_started:
                await self._send_413(send)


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
    app.add_middleware(
        _UploadBodyLimitMiddleware,
        upload_path=f"{cfg.api_v1_prefix.rstrip('/')}/files/upload",
        max_file_mb=cfg.max_upload_file_mb,
    )

    @app.middleware("http")
    async def request_id_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        incoming_id = request.headers.get(REQUEST_ID_HEADER, "").strip()
        request_id = incoming_id[:64] if incoming_id else uuid.uuid4().hex
        set_request_id(request_id)
        set_tenant_id("-")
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

    app.include_router(access_router, prefix=cfg.api_v1_prefix)
    app.include_router(auth_router, prefix=cfg.api_v1_prefix)
    app.include_router(tenants_router, prefix=cfg.api_v1_prefix)
    app.include_router(datasources_router, prefix=cfg.api_v1_prefix)
    app.include_router(explorer_router, prefix=cfg.api_v1_prefix)
    app.include_router(files_router, prefix=cfg.api_v1_prefix)
    app.include_router(audit_router, prefix=cfg.api_v1_prefix)
    app.include_router(governance_router, prefix=cfg.api_v1_prefix)
    app.include_router(semantic_router, prefix=cfg.api_v1_prefix)
    app.include_router(dashboard_router, prefix=cfg.api_v1_prefix)
    app.include_router(chat_router, prefix=cfg.api_v1_prefix)
    return app


app = create_app()
