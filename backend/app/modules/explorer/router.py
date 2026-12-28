"""FastAPI HTTP router for /api/v1/datasources/{id}/explorer/*."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.session import get_db_session
from app.modules.auth.dependencies import require_operation
from app.modules.datasources.repository import DatasourceRepository
from app.modules.datasources.service import DatasourceService
from app.modules.explorer.schemas import (
    ExplorerPreviewRequest,
    ExplorerPreviewResponse,
    ExplorerTableSchemaResponse,
    ExplorerTreeResponse,
)
from app.modules.explorer.service import ExplorerService
from app.modules.query_guard.contracts import UserSecurityContext

router = APIRouter(prefix="/datasources/{datasource_id}/explorer", tags=["explorer"])


def get_explorer_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> ExplorerService:
    ds_service = DatasourceService(DatasourceRepository(session), settings)
    return ExplorerService(session, ds_service)


@router.get("/tree", response_model=ExplorerTreeResponse)
async def get_explorer_tree(
    datasource_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("explorer:read_registered")),
    service: ExplorerService = Depends(get_explorer_service),
) -> ExplorerTreeResponse:
    return await service.get_tree(datasource_id, ctx)


@router.get("/tables/{table_ref:path}/schema", response_model=ExplorerTableSchemaResponse)
async def get_explorer_table_schema(
    datasource_id: uuid.UUID,
    table_ref: str,
    ctx: UserSecurityContext = Depends(require_operation("explorer:read_registered")),
    service: ExplorerService = Depends(get_explorer_service),
) -> ExplorerTableSchemaResponse:
    return await service.get_table_schema(datasource_id, table_ref, ctx)


@router.post("/tables/{table_ref:path}/preview", response_model=ExplorerPreviewResponse)
async def preview_explorer_table(
    datasource_id: uuid.UUID,
    table_ref: str,
    payload: ExplorerPreviewRequest = ExplorerPreviewRequest(),
    ctx: UserSecurityContext = Depends(require_operation("explorer:read_registered")),
    service: ExplorerService = Depends(get_explorer_service),
) -> ExplorerPreviewResponse:
    return await service.preview_table(datasource_id, table_ref, payload, ctx)
