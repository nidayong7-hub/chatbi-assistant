"""FastAPI HTTP router for /api/v1/governance (strictly admin-only)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ForbiddenError
from app.db.session import get_db_session
from app.modules.auth.dependencies import require_roles
from app.modules.governance.repository import GovernanceRepository
from app.modules.governance.schemas import (
    CLSPolicyCreate,
    CLSPolicyItem,
    CLSPolicyListResponse,
    CLSPolicyUpdate,
    DeleteGovernanceResponse,
    DomainPermissionBatchPutRequest,
    DomainPermissionItem,
    DomainPermissionListResponse,
    DomainPermissionUpsertRequest,
    EffectiveAccessPreviewRequest,
    EffectiveAccessPreviewResponse,
    GovernanceOptionsResponse,
    GovernanceResetPasswordRequest,
    GovernanceResetPasswordResponse,
    GovernanceRoleListResponse,
    GovernanceUserCreate,
    GovernanceUserItem,
    GovernanceUserListResponse,
    GovernanceUserUpdate,
    RLSPolicyCreate,
    RLSPolicyItem,
    RLSPolicyListResponse,
    RLSPolicyUpdate,
)
from app.modules.governance.service import GovernanceService
from app.modules.query_guard.contracts import UserSecurityContext


def legacy_read_only(request: Request) -> None:
    if request.method != "GET":
        raise ForbiddenError("旧治理接口已只读，请使用用户与权限", code="ACCESS_V2_REQUIRED")


router = APIRouter(
    prefix="/governance", tags=["governance"], dependencies=[Depends(legacy_read_only)]
)


def get_governance_service(
    session: AsyncSession = Depends(get_db_session),
) -> GovernanceService:
    return GovernanceService(GovernanceRepository(session))


# ---------------------------------------------------------------------------
# Users & Roles
# ---------------------------------------------------------------------------
@router.get("/users", response_model=GovernanceUserListResponse)
async def list_users(
    keyword: str | None = Query(default=None, max_length=120),
    role: str | None = Query(default=None, max_length=64),
    is_active: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> GovernanceUserListResponse:
    return await service.list_users(
        tenant_id=ctx.effective_tenant_id,
        keyword=keyword,
        role_name=role,
        is_active=is_active,
        page=page,
        page_size=page_size,
    )


@router.post("/users", response_model=GovernanceUserItem, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: GovernanceUserCreate,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> GovernanceUserItem:
    return await service.create_user(payload, actor=ctx)


@router.patch("/users/{user_id}", response_model=GovernanceUserItem)
async def update_user(
    user_id: uuid.UUID,
    payload: GovernanceUserUpdate,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> GovernanceUserItem:
    return await service.update_user(user_id, payload, actor=ctx)


@router.post("/users/{user_id}/reset-password", response_model=GovernanceResetPasswordResponse)
async def reset_user_password(
    user_id: uuid.UUID,
    payload: GovernanceResetPasswordRequest,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> GovernanceResetPasswordResponse:
    return await service.reset_password(user_id, payload, actor=ctx)


@router.get("/roles", response_model=GovernanceRoleListResponse)
async def list_roles(
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> GovernanceRoleListResponse:
    return await service.list_roles(actor=ctx)


@router.get("/options", response_model=GovernanceOptionsResponse)
async def get_governance_options(
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> GovernanceOptionsResponse:
    return await service.get_options(tenant_id=ctx.effective_tenant_id)


# ---------------------------------------------------------------------------
# Domain Permissions
# ---------------------------------------------------------------------------
@router.get("/domain-permissions", response_model=DomainPermissionListResponse)
async def list_domain_permissions(
    domain_id: uuid.UUID | None = Query(default=None),
    subject_type: str | None = Query(default=None),
    subject_id: uuid.UUID | None = Query(default=None),
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> DomainPermissionListResponse:
    return await service.list_domain_permissions(
        tenant_id=ctx.effective_tenant_id,
        domain_id=domain_id,
        subject_type=subject_type,
        subject_id=subject_id,
    )


@router.put("/domain-permissions", response_model=DomainPermissionListResponse)
async def batch_put_domain_permissions(
    payload: DomainPermissionBatchPutRequest,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> DomainPermissionListResponse:
    return await service.batch_upsert_domain_permissions(payload, tenant_id=ctx.effective_tenant_id)


@router.post("/domain-permissions", response_model=DomainPermissionItem)
async def upsert_domain_permission(
    payload: DomainPermissionUpsertRequest,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> DomainPermissionItem:
    return await service.upsert_domain_permission(payload, tenant_id=ctx.effective_tenant_id)


@router.delete("/domain-permissions/{permission_id}", response_model=DeleteGovernanceResponse)
async def delete_domain_permission(
    permission_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> DeleteGovernanceResponse:
    await service.delete_domain_permission(permission_id, tenant_id=ctx.effective_tenant_id)
    return DeleteGovernanceResponse(id=permission_id)


# ---------------------------------------------------------------------------
# RLS Policies
# ---------------------------------------------------------------------------
@router.get("/rls-policies", response_model=RLSPolicyListResponse)
async def list_rls_policies(
    dataset_id: uuid.UUID | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> RLSPolicyListResponse:
    return await service.list_rls_policies(
        tenant_id=ctx.effective_tenant_id, dataset_id=dataset_id, is_active=is_active
    )


@router.post("/rls-policies", response_model=RLSPolicyItem, status_code=status.HTTP_201_CREATED)
async def create_rls_policy(
    payload: RLSPolicyCreate,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> RLSPolicyItem:
    return await service.create_rls_policy(payload, tenant_id=ctx.effective_tenant_id)


@router.patch("/rls-policies/{policy_id}", response_model=RLSPolicyItem)
async def update_rls_policy(
    policy_id: uuid.UUID,
    payload: RLSPolicyUpdate,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> RLSPolicyItem:
    return await service.update_rls_policy(policy_id, payload, tenant_id=ctx.effective_tenant_id)


@router.delete("/rls-policies/{policy_id}", response_model=DeleteGovernanceResponse)
async def delete_rls_policy(
    policy_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> DeleteGovernanceResponse:
    await service.delete_rls_policy(policy_id, tenant_id=ctx.effective_tenant_id)
    return DeleteGovernanceResponse(id=policy_id)


# ---------------------------------------------------------------------------
# CLS Policies
# ---------------------------------------------------------------------------
@router.get("/cls-policies", response_model=CLSPolicyListResponse)
async def list_cls_policies(
    dataset_id: uuid.UUID | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> CLSPolicyListResponse:
    return await service.list_cls_policies(
        tenant_id=ctx.effective_tenant_id, dataset_id=dataset_id, is_active=is_active
    )


@router.post("/cls-policies", response_model=CLSPolicyItem, status_code=status.HTTP_201_CREATED)
async def create_cls_policy(
    payload: CLSPolicyCreate,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> CLSPolicyItem:
    return await service.create_cls_policy(payload, tenant_id=ctx.effective_tenant_id)


@router.patch("/cls-policies/{policy_id}", response_model=CLSPolicyItem)
async def update_cls_policy(
    policy_id: uuid.UUID,
    payload: CLSPolicyUpdate,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> CLSPolicyItem:
    return await service.update_cls_policy(policy_id, payload, tenant_id=ctx.effective_tenant_id)


@router.delete("/cls-policies/{policy_id}", response_model=DeleteGovernanceResponse)
async def delete_cls_policy(
    policy_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> DeleteGovernanceResponse:
    await service.delete_cls_policy(policy_id, tenant_id=ctx.effective_tenant_id)
    return DeleteGovernanceResponse(id=policy_id)


# ---------------------------------------------------------------------------
# Effective Access Preview
# ---------------------------------------------------------------------------
@router.post("/preview-effective-access", response_model=EffectiveAccessPreviewResponse)
async def preview_effective_access(
    payload: EffectiveAccessPreviewRequest,
    ctx: UserSecurityContext = Depends(require_roles("admin")),
    service: GovernanceService = Depends(get_governance_service),
) -> EffectiveAccessPreviewResponse:
    return await service.preview_effective_access(payload, tenant_id=ctx.effective_tenant_id)
