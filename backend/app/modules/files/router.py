"""FastAPI HTTP router for /api/v1/files."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.session import get_db_session
from app.modules.auth.dependencies import get_current_user_context, require_roles
from app.modules.files.schemas import (
    CleanupExpiredResponse,
    FileUploadResponse,
    UploadedFileItem,
)
from app.modules.files.service import FileUploadService
from app.modules.query_guard.contracts import UserSecurityContext

router = APIRouter(prefix="/files", tags=["files"])


def get_file_upload_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> FileUploadService:
    return FileUploadService(session, settings)


@router.post("/upload", response_model=FileUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_file(
    file: UploadFile = File(...),
    ttl_hours: int = Form(default=24),
    ctx: UserSecurityContext = Depends(get_current_user_context),
    service: FileUploadService = Depends(get_file_upload_service),
) -> FileUploadResponse:
    content = await file.read()
    return await service.ingest_file(
        filename=file.filename or "upload.csv",
        content=content,
        ttl_hours=ttl_hours,
        user_ctx=ctx,
    )


@router.get("", response_model=list[UploadedFileItem])
async def list_uploaded_files(
    ctx: UserSecurityContext = Depends(get_current_user_context),
    service: FileUploadService = Depends(get_file_upload_service),
) -> list[UploadedFileItem]:
    return await service.list_files(ctx)


@router.delete("/{file_id}")
async def delete_uploaded_file(
    file_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(get_current_user_context),
    service: FileUploadService = Depends(get_file_upload_service),
) -> dict[str, object]:
    await service.delete_file(file_id, ctx)
    return {"ok": True, "id": str(file_id)}


@router.post("/cleanup", response_model=CleanupExpiredResponse)
async def cleanup_expired_files(
    _ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: FileUploadService = Depends(get_file_upload_service),
) -> CleanupExpiredResponse:
    return await service.cleanup_expired_files()
