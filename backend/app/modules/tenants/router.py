"""FastAPI HTTP router for /api/v1/platform/tenants (strictly super_admin-only)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.modules.auth.dependencies import require_super_admin
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.tenants.repository import TenantRepository
from app.modules.tenants.schemas import (
    TenantCreateRequest,
    TenantCreateResponse,
    TenantItem,
    TenantListResponse,
    TenantStatusActionResponse,
    TenantSuspendRequest,
    TenantUpdateRequest,
)
from app.modules.tenants.service import TenantService

router = APIRouter(prefix="/platform/tenants", tags=["platform-tenants"])


def get_tenant_service(
    session: AsyncSession = Depends(get_db_session),
) -> TenantService:
    return TenantService(TenantRepository(session))


@router.get("", response_model=TenantListResponse)
async def list_tenants(
    keyword: str | None = Query(default=None, max_length=120),
    status_filter: str | None = Query(default=None, alias="status", max_length=32),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    _ctx: UserSecurityContext = Depends(require_super_admin),
    service: TenantService = Depends(get_tenant_service),
) -> TenantListResponse:
    return await service.list_tenants(
        keyword=keyword,
        status=status_filter,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=TenantCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_tenant(
    payload: TenantCreateRequest,
    ctx: UserSecurityContext = Depends(require_super_admin),
    service: TenantService = Depends(get_tenant_service),
) -> TenantCreateResponse:
    return await service.create_tenant(payload, actor=ctx)


@router.get("/{tenant_id}", response_model=TenantItem)
async def get_tenant(
    tenant_id: uuid.UUID,
    _ctx: UserSecurityContext = Depends(require_super_admin),
    service: TenantService = Depends(get_tenant_service),
) -> TenantItem:
    return await service.get_tenant(tenant_id)


@router.patch("/{tenant_id}", response_model=TenantItem)
async def update_tenant(
    tenant_id: uuid.UUID,
    payload: TenantUpdateRequest,
    ctx: UserSecurityContext = Depends(require_super_admin),
    service: TenantService = Depends(get_tenant_service),
) -> TenantItem:
    return await service.update_tenant(tenant_id, payload, actor=ctx)


@router.post("/{tenant_id}/suspend", response_model=TenantStatusActionResponse)
async def suspend_tenant(
    tenant_id: uuid.UUID,
    payload: TenantSuspendRequest | None = None,
    ctx: UserSecurityContext = Depends(require_super_admin),
    service: TenantService = Depends(get_tenant_service),
) -> TenantStatusActionResponse:
    return await service.suspend_tenant(tenant_id, payload, actor=ctx)


@router.post("/{tenant_id}/activate", response_model=TenantStatusActionResponse)
async def activate_tenant(
    tenant_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_super_admin),
    service: TenantService = Depends(get_tenant_service),
) -> TenantStatusActionResponse:
    return await service.activate_tenant(tenant_id, actor=ctx)
