"""Domain service for platform-level tenant lifecycle and quota enforcement."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.core.security import hash_password
from app.db.models.auth import Role, User, UserRole
from app.db.models.tenant import Tenant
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

logger = logging.getLogger("app.tenants")


async def enforce_tenant_quota(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    quota_key: str,
    current_count: int,
) -> None:
    """Raise 403 TENANT_QUOTA_EXCEEDED if tenant defines quota_json[quota_key] and limit is hit."""
    tenant = (
        await session.execute(select(Tenant).where(Tenant.id == tenant_id))
    ).scalar_one_or_none()
    if tenant is None:
        return
    limit = (tenant.quota_json or {}).get(quota_key)
    if isinstance(limit, int) and not isinstance(limit, bool) and current_count >= limit:
        raise ForbiddenError(
            f"Tenant quota exceeded for '{quota_key}' (limit={limit})",
            code="TENANT_QUOTA_EXCEEDED",
        )


class TenantService:
    def __init__(self, repo: TenantRepository) -> None:
        self._repo = repo

    @staticmethod
    def _to_item(
        tenant: Tenant,
        *,
        user_count: int = 0,
        datasource_count: int = 0,
        domain_count: int = 0,
    ) -> TenantItem:
        return TenantItem(
            id=tenant.id,
            code=tenant.code,
            name=tenant.name,
            status=tenant.status,
            plan=tenant.plan,
            is_default=tenant.is_default,
            quota_json=dict(tenant.quota_json or {}),
            settings_json=dict(tenant.settings_json or {}),
            user_count=user_count,
            datasource_count=datasource_count,
            domain_count=domain_count,
            created_at=tenant.created_at,
            updated_at=tenant.updated_at,
        )

    async def list_tenants(
        self,
        *,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> TenantListResponse:
        tenants, total = await self._repo.list_tenants(
            keyword=keyword,
            status=status,
            page=page,
            page_size=page_size,
        )
        tids = [t.id for t in tenants]
        u_counts, ds_counts, dom_counts = await self._repo.get_counts_for_tenants(tids)
        items = [
            self._to_item(
                t,
                user_count=u_counts.get(t.id, 0),
                datasource_count=ds_counts.get(t.id, 0),
                domain_count=dom_counts.get(t.id, 0),
            )
            for t in tenants
        ]
        return TenantListResponse(items=items, total=total, page=page, page_size=page_size)

    async def get_tenant(self, tenant_id: uuid.UUID) -> TenantItem:
        tenant = await self._repo.get_by_id(tenant_id)
        if tenant is None:
            raise NotFoundError("Tenant not found", code="TENANT_NOT_FOUND")
        u_counts, ds_counts, dom_counts = await self._repo.get_counts_for_tenants([tenant.id])
        return self._to_item(
            tenant,
            user_count=u_counts.get(tenant.id, 0),
            datasource_count=ds_counts.get(tenant.id, 0),
            domain_count=dom_counts.get(tenant.id, 0),
        )

    async def create_tenant(
        self,
        payload: TenantCreateRequest,
        *,
        actor: UserSecurityContext,
    ) -> TenantCreateResponse:
        if await self._repo.get_by_code(payload.code) is not None:
            raise ConflictError(
                f"Tenant code '{payload.code}' already exists",
                code="TENANT_CODE_CONFLICT",
            )

        admin_spec = payload.initial_admin
        if await self._repo.get_user_by_username_or_email(admin_spec.username, admin_spec.email):
            raise ConflictError(
                "Initial admin username or email already exists",
                code="USER_ALREADY_EXISTS",
            )

        tenant = Tenant(
            code=payload.code,
            name=payload.name,
            status="active",
            plan=payload.plan,
            is_default=False,
            quota_json=dict(payload.quota_json),
            settings_json=dict(payload.settings_json),
        )
        self._repo.add(tenant)
        await self._repo.flush()

        # Initialize per-tenant built-in roles (viewer, analyst, admin) & AccessState
        builtin_roles = (
            ("viewer", "业务用户（问数、看板、已授权数据集浏览、上传文件、本人链路摘要）"),
            ("analyst", "分析师（含业务用户全部能力 + 语义层读写与编辑 + 研发链路追踪）"),
            ("admin", "企业管理员（本租户全部功能 + 原始表浏览 + 未建模问数）"),
        )
        admin_role: Role | None = None
        for rname, rdesc in builtin_roles:
            existing_role = (
                await self._repo.session.execute(
                    select(Role).where(Role.tenant_id == tenant.id, Role.name == rname)
                )
            ).scalar_one_or_none()
            if existing_role is None:
                existing_role = Role(
                    tenant_id=tenant.id,
                    name=rname,
                    description=rdesc,
                    scope="tenant",
                    is_system=True,
                )
                self._repo.add(existing_role)
                await self._repo.flush()
            if rname == "admin":
                admin_role = existing_role
        assert admin_role is not None

        from app.db.models.access import AccessState

        self._repo.add(AccessState(tenant_id=tenant.id, revision=0, config={}))
        await self._repo.flush()

        admin_user = User(
            tenant_id=tenant.id,
            username=admin_spec.username,
            email=admin_spec.email,
            display_name=admin_spec.display_name,
            password_hash=hash_password(admin_spec.password),
            is_active=True,
        )
        self._repo.add(admin_user)
        await self._repo.flush()

        self._repo.add(UserRole(user_id=admin_user.id, role_id=admin_role.id))
        await self._repo.commit()

        logger.info(
            "Platform tenant created",
            extra={
                "actor_user_id": str(actor.user_id),
                "new_tenant_id": str(tenant.id),
                "tenant_code": tenant.code,
                "initial_admin": admin_user.username,
            },
        )
        item = self._to_item(tenant, user_count=1, datasource_count=0, domain_count=0)
        return TenantCreateResponse(
            tenant=item,
            initial_admin_id=admin_user.id,
            initial_admin_username=admin_user.username,
        )

    async def update_tenant(
        self,
        tenant_id: uuid.UUID,
        payload: TenantUpdateRequest,
        *,
        actor: UserSecurityContext,
    ) -> TenantItem:
        tenant = await self._repo.get_by_id(tenant_id)
        if tenant is None:
            raise NotFoundError("Tenant not found", code="TENANT_NOT_FOUND")

        if payload.name is not None:
            tenant.name = payload.name
        if payload.plan is not None:
            tenant.plan = payload.plan
        if payload.quota_json is not None:
            tenant.quota_json = dict(payload.quota_json)
        if payload.settings_json is not None:
            tenant.settings_json = dict(payload.settings_json)

        await self._repo.commit()
        logger.info(
            "Platform tenant updated",
            extra={"actor_user_id": str(actor.user_id), "target_tenant_id": str(tenant.id)},
        )
        return await self.get_tenant(tenant.id)

    async def suspend_tenant(
        self,
        tenant_id: uuid.UUID,
        payload: TenantSuspendRequest | None,
        *,
        actor: UserSecurityContext,
    ) -> TenantStatusActionResponse:
        tenant = await self._repo.get_by_id(tenant_id)
        if tenant is None:
            raise NotFoundError("Tenant not found", code="TENANT_NOT_FOUND")
        if tenant.is_default:
            raise BadRequestError(
                "The default platform tenant cannot be suspended",
                code="DEFAULT_TENANT_PROTECTED",
            )
        if tenant.id == actor.tenant_id:
            raise BadRequestError(
                "Cannot suspend your own home tenant",
                code="SELF_TENANT_PROTECTED",
            )

        tenant.status = "suspended"
        if payload and payload.reason:
            settings = dict(tenant.settings_json or {})
            settings["suspend_reason"] = payload.reason
            tenant.settings_json = settings

        revoked = await self._repo.revoke_all_tenant_refresh_tokens(tenant.id)
        await self._repo.commit()

        logger.warning(
            "Platform tenant suspended",
            extra={
                "actor_user_id": str(actor.user_id),
                "target_tenant_id": str(tenant.id),
                "revoked_sessions": revoked,
            },
        )
        item = await self.get_tenant(tenant.id)
        return TenantStatusActionResponse(tenant=item, revoked_sessions=revoked)

    async def activate_tenant(
        self,
        tenant_id: uuid.UUID,
        *,
        actor: UserSecurityContext,
    ) -> TenantStatusActionResponse:
        tenant = await self._repo.get_by_id(tenant_id)
        if tenant is None:
            raise NotFoundError("Tenant not found", code="TENANT_NOT_FOUND")

        tenant.status = "active"
        if "suspend_reason" in (tenant.settings_json or {}):
            settings = dict(tenant.settings_json or {})
            settings.pop("suspend_reason", None)
            tenant.settings_json = settings
        await self._repo.commit()

        logger.info(
            "Platform tenant activated",
            extra={"actor_user_id": str(actor.user_id), "target_tenant_id": str(tenant.id)},
        )
        item = await self.get_tenant(tenant.id)
        return TenantStatusActionResponse(tenant=item, revoked_sessions=0)
