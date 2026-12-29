"""FastAPI HTTP router for /api/v1/datasources."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.session import get_db_session
from app.modules.auth.dependencies import get_current_user_context, require_operation
from app.modules.datasources.repository import DatasourceRepository
from app.modules.datasources.schemas import (
    CreateDatasourceRequest,
    DatasourceItemResponse,
    DatasourceTestResponse,
    DeleteDatasourceResponse,
    UpdateDatasourceRequest,
)
from app.modules.datasources.service import DatasourceService
from app.modules.query_guard.contracts import UserSecurityContext

router = APIRouter(prefix="/datasources", tags=["datasources"])


def get_datasource_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> DatasourceService:
    return DatasourceService(DatasourceRepository(session), settings)


@router.get("", response_model=list[DatasourceItemResponse])
async def list_datasources(
    ctx: UserSecurityContext = Depends(get_current_user_context),
    service: DatasourceService = Depends(get_datasource_service),
) -> list[DatasourceItemResponse]:
    return await service.list_datasources(ctx, active_only=True)


@router.post("/test", response_model=DatasourceTestResponse)
async def test_inline_datasource(
    payload: CreateDatasourceRequest,
    _ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: DatasourceService = Depends(get_datasource_service),
) -> DatasourceTestResponse:
    return await service.test_inline_connection(payload)


@router.post("", response_model=DatasourceItemResponse, status_code=status.HTTP_201_CREATED)
async def create_datasource(
    payload: CreateDatasourceRequest,
    ctx: UserSecurityContext = Depends(require_operation("datasources:manage")),
    service: DatasourceService = Depends(get_datasource_service),
) -> DatasourceItemResponse:
    return await service.create_datasource(payload, ctx)


@router.get("/{datasource_id}", response_model=DatasourceItemResponse)
async def get_datasource(
    datasource_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(get_current_user_context),
    service: DatasourceService = Depends(get_datasource_service),
) -> DatasourceItemResponse:
    return await service.get_datasource(datasource_id, ctx)


@router.patch("/{datasource_id}", response_model=DatasourceItemResponse)
async def update_datasource(
    datasource_id: uuid.UUID,
    payload: UpdateDatasourceRequest,
    ctx: UserSecurityContext = Depends(require_operation("datasources:manage")),
    service: DatasourceService = Depends(get_datasource_service),
) -> DatasourceItemResponse:
    return await service.update_datasource(datasource_id, payload, ctx)


@router.delete("/{datasource_id}", response_model=DeleteDatasourceResponse)
async def delete_datasource(
    datasource_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("datasources:manage")),
    service: DatasourceService = Depends(get_datasource_service),
) -> DeleteDatasourceResponse:
    await service.delete_datasource(datasource_id, ctx)
    return DeleteDatasourceResponse(ok=True, id=datasource_id)


@router.post("/{datasource_id}/test", response_model=DatasourceTestResponse)
async def test_existing_datasource(
    datasource_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(get_current_user_context),
    service: DatasourceService = Depends(get_datasource_service),
) -> DatasourceTestResponse:
    return await service.test_existing_datasource(datasource_id, ctx)
