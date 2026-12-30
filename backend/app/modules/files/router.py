"""FastAPI HTTP router for /api/v1/files."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import BadRequestError
from app.db.session import get_db_session
from app.modules.auth.dependencies import require_operation
from app.modules.files.schemas import (
    CleanupExpiredResponse,
    FileUploadResponse,
    UploadedFileItem,
)
from app.modules.files.service import FileUploadService
from app.modules.query_guard.contracts import UserSecurityContext

router = APIRouter(prefix="/files", tags=["files"])
_UPLOAD_CHUNK_BYTES = 1024 * 1024  # 1 MiB


def get_file_upload_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> FileUploadService:
    return FileUploadService(session, settings)


async def _read_upload_bounded(file: UploadFile, *, max_bytes: int, max_mb: int) -> bytes:
    """Stream upload in chunks and abort early before exhausting memory."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(_UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            await file.close()
            raise BadRequestError(
                f"File exceeds maximum allowed size ({max_mb} MB)",
                code="FILE_TOO_LARGE",
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/upload", response_model=FileUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_file(
    file: UploadFile = File(...),
    ttl_hours: int = Form(default=24),
    ctx: UserSecurityContext = Depends(require_operation("files:upload")),
    settings: Settings = Depends(get_settings),
    service: FileUploadService = Depends(get_file_upload_service),
) -> FileUploadResponse:
    max_bytes = settings.max_upload_file_mb * 1024 * 1024
    content = await _read_upload_bounded(
        file, max_bytes=max_bytes, max_mb=settings.max_upload_file_mb
    )
    return await service.ingest_file(
        filename=file.filename or "upload.csv",
        content=content,
        ttl_hours=ttl_hours,
        user_ctx=ctx,
    )


@router.get("", response_model=list[UploadedFileItem])
async def list_uploaded_files(
    ctx: UserSecurityContext = Depends(require_operation("files:upload")),
    service: FileUploadService = Depends(get_file_upload_service),
) -> list[UploadedFileItem]:
    return await service.list_files(ctx)


@router.delete("/{file_id}")
async def delete_uploaded_file(
    file_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("files:upload")),
    service: FileUploadService = Depends(get_file_upload_service),
) -> dict[str, object]:
    await service.delete_file(file_id, ctx)
    return {"ok": True, "id": str(file_id)}


@router.post("/cleanup", response_model=CleanupExpiredResponse)
async def cleanup_expired_files(
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    service: FileUploadService = Depends(get_file_upload_service),
) -> CleanupExpiredResponse:
    return await service.cleanup_expired_files(tenant_id=ctx.effective_tenant_id)
