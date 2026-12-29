"""Business logic for RBAC/ABAC governance, anti-lockout, and access simulation."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from app.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.core.security import hash_password
from app.db.models.auth import User
from app.db.models.governance import CLSPolicy, DomainPermission, RLSPolicy
from app.db.models.semantic import Dataset
from app.db.models.tenant import DEFAULT_TENANT_ID
from app.modules.auth.service import compute_role_capabilities
from app.modules.governance.repository import GovernanceRepository
from app.modules.governance.schemas import (
    CLSPolicyCreate,
    CLSPolicyItem,
    CLSPolicyListResponse,
    CLSPolicyUpdate,
    DomainPermissionBatchPutRequest,
    DomainPermissionItem,
    DomainPermissionListResponse,
    DomainPermissionUpsertRequest,
    EffectiveAccessPreviewRequest,
    EffectiveAccessPreviewResponse,
    EffectiveColumnCLSItem,
    EffectiveDomainAccessItem,
    EffectiveRLSMatchItem,
    GovernanceDatasetOption,
    GovernanceDomainOption,
    GovernanceOptionsResponse,
    GovernanceResetPasswordRequest,
    GovernanceResetPasswordResponse,
    GovernanceRoleItem,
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
from app.modules.query_guard import (
    CLSAction,
    CLSRule,
    DatasetGuardConfig,
    QueryGuardError,
    RLSPredicateRule,
    SqlGlotQueryGuardrail,
    UserSecurityContext,
    normalize_dialect,
)
from app.modules.tenants.service import enforce_tenant_quota

logger = logging.getLogger("app.governance")

_CLS_SEVERITY: dict[CLSAction, int] = {
    "allow": 0,
    "mask_partial": 1,
    "mask_hash": 2,
    "deny": 3,
}

_CLS_DESCRIPTIONS: dict[CLSAction, str] = {
    "allow": "明文可见",
    "mask_partial": "部分掩码脱敏",
    "mask_hash": "MD5 哈希脱敏",
    "deny": "禁访拦截（不可查询）",
}


def _quote_ident(name: str, dialect: str) -> str:
    if dialect in ("mysql", "starrocks", "doris", "clickhouse"):
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


class GovernanceService:
    """Enforces admin-only RBAC/ABAC governance rules and session revocation."""

    def __init__(
        self,
        repo: GovernanceRepository,
        guardrail: SqlGlotQueryGuardrail | None = None,
    ) -> None:
        self._repo = repo
        self._guardrail = guardrail or SqlGlotQueryGuardrail()

    # ------------------------------------------------------------------
    # Users & Roles
    # ------------------------------------------------------------------
    async def list_users(
        self,
        *,
        tenant_id: uuid.UUID,
        keyword: str | None = None,
        role_name: str | None = None,
        is_active: bool | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> GovernanceUserListResponse:
        users, total = await self._repo.list_users(
            tenant_id=tenant_id,
            keyword=keyword,
            role_name=role_name,
            is_active=is_active,
            page=page,
            page_size=page_size,
        )
        uids = [u.id for u in users]
        roles_map = await self._repo.get_user_roles_map(uids)
        sessions_map = await self._repo.get_active_session_counts(uids)
        items = [
            GovernanceUserItem(
                id=u.id,
                tenant_id=u.tenant_id,
                username=u.username,
                email=u.email,
                display_name=u.display_name,
                is_active=u.is_active,
                roles=[rn for _, rn in roles_map.get(u.id, [])],
                role_ids=[rid for rid, _ in roles_map.get(u.id, [])],
                attributes_json=dict(u.attributes_json or {}),
                active_session_count=sessions_map.get(u.id, 0),
                last_login_at=u.last_login_at,
                created_at=u.created_at,
                updated_at=u.updated_at,
            )
            for u in users
        ]
        return GovernanceUserListResponse(items=items, total=total, page=page, page_size=page_size)

    async def _user_to_item(self, user: User) -> GovernanceUserItem:
        roles_map = await self._repo.get_user_roles_map([user.id])
        sessions_map = await self._repo.get_active_session_counts([user.id])
        return GovernanceUserItem(
            id=user.id,
            tenant_id=user.tenant_id,
            username=user.username,
            email=user.email,
            display_name=user.display_name,
            is_active=user.is_active,
            roles=[rn for _, rn in roles_map.get(user.id, [])],
            role_ids=[rid for rid, _ in roles_map.get(user.id, [])],
            attributes_json=dict(user.attributes_json or {}),
            active_session_count=sessions_map.get(user.id, 0),
            last_login_at=user.last_login_at,
            created_at=user.created_at,
            updated_at=user.updated_at,
        )

    async def create_user(
        self,
        payload: GovernanceUserCreate,
        *,
        actor: UserSecurityContext,
    ) -> GovernanceUserItem:
        tenant_id = actor.effective_tenant_id
        current_count = await self._repo.count_users(tenant_id)
        await enforce_tenant_quota(
            self._repo.session,
            tenant_id=tenant_id,
            quota_key="max_users",
            current_count=current_count,
        )

        existing = await self._repo.get_user_by_username_or_email(payload.username, payload.email)
        if existing is not None:
            raise ConflictError(
                "A user with that username or email already exists",
                code="USER_ALREADY_EXISTS",
            )
        roles = await self._repo.get_roles_by_names(payload.roles)
        found_names = {r.name.lower() for r in roles}
        missing = [rn for rn in payload.roles if rn.lower() not in found_names]
        if missing:
            raise BadRequestError(
                f"Unknown role(s): {', '.join(missing)}",
                code="INVALID_ROLE",
            )
        allow_platform_roles = (
            actor.is_super_admin
            and tenant_id == actor.tenant_id
            and tenant_id == DEFAULT_TENANT_ID
        )
        if not allow_platform_roles and any(
            r.scope == "platform" or r.name == "super_admin" for r in roles
        ):
            raise ForbiddenError(
                "Platform-level roles cannot be assigned in this tenant context",
                code="PLATFORM_ROLE_FORBIDDEN",
            )

        user = User(
            tenant_id=tenant_id,
            username=payload.username,
            email=payload.email,
            display_name=payload.display_name,
            password_hash=hash_password(payload.password),
            is_active=payload.is_active,
            attributes_json=dict(payload.attributes_json),
        )
        await self._repo.add(user)
        await self._repo.set_user_roles(user.id, [r.id for r in roles])
        await self._repo.commit()

        logger.info(
            "Governance user created",
            extra={
                "actor_id": str(actor.user_id),
                "tenant_id": str(tenant_id),
                "target_user_id": str(user.id),
                "roles": [r.name for r in roles],
            },
        )
        return await self._user_to_item(user)

    async def update_user(
        self,
        user_id: uuid.UUID,
        payload: GovernanceUserUpdate,
        *,
        actor: UserSecurityContext,
    ) -> GovernanceUserItem:
        tenant_id = actor.effective_tenant_id
        user = await self._repo.get_user_by_id(user_id, tenant_id=tenant_id)
        if user is None:
            raise NotFoundError("User not found", code="USER_NOT_FOUND")

        roles_map = await self._repo.get_user_roles_map([user.id])
        current_role_names = sorted(rn for _, rn in roles_map.get(user.id, []))
        if "super_admin" in current_role_names and not actor.is_super_admin:
            raise ForbiddenError(
                "Tenant administrators cannot modify a platform super_admin account",
                code="PLATFORM_ROLE_FORBIDDEN",
            )
        was_active_admin = user.is_active and ("admin" in current_role_names)
        was_active_super_admin = user.is_active and ("super_admin" in current_role_names)

        next_is_active = user.is_active if payload.is_active is None else payload.is_active
        next_role_names = current_role_names
        next_role_ids: list[uuid.UUID] | None = None

        allow_platform_roles = (
            actor.is_super_admin
            and tenant_id == actor.tenant_id
            and tenant_id == DEFAULT_TENANT_ID
        )
        if payload.roles is not None:
            role_objs = await self._repo.get_roles_by_names(payload.roles)
            found_names = {r.name.lower() for r in role_objs}
            missing = [rn for rn in payload.roles if rn.lower() not in found_names]
            if missing:
                raise BadRequestError(
                    f"Unknown role(s): {', '.join(missing)}",
                    code="INVALID_ROLE",
                )
            if not allow_platform_roles and any(
                r.scope == "platform" or r.name == "super_admin" for r in role_objs
            ):
                raise ForbiddenError(
                    "Platform-level roles cannot be assigned in this tenant context",
                    code="PLATFORM_ROLE_FORBIDDEN",
                )
            next_role_names = sorted(r.name for r in role_objs)
            next_role_ids = [r.id for r in role_objs]

        will_be_active_admin = next_is_active and ("admin" in next_role_names)
        if was_active_admin and not will_be_active_admin:
            active_admin_count = await self._repo.count_active_admins(tenant_id)
            if active_admin_count <= 1:
                raise ConflictError(
                    "Cannot disable or demote the last active admin user",
                    code="LAST_ADMIN_PROTECTION",
                )

        will_be_active_super_admin = next_is_active and ("super_admin" in next_role_names)
        if was_active_super_admin and not will_be_active_super_admin:
            active_super_count = await self._repo.count_active_super_admins()
            if active_super_count <= 1:
                raise ConflictError(
                    "Cannot disable or demote the last active super_admin user",
                    code="LAST_SUPER_ADMIN_PROTECTION",
                )

        if payload.email is not None and payload.email != user.email:
            clash = await self._repo.get_user_by_email_excluding(
                payload.email, exclude_user_id=user.id
            )
            if clash is not None:
                raise ConflictError("Email is already in use", code="EMAIL_ALREADY_EXISTS")
            user.email = payload.email

        if payload.display_name is not None:
            user.display_name = payload.display_name

        must_revoke_sessions = False
        if payload.is_active is not None and payload.is_active != user.is_active:
            user.is_active = payload.is_active
            if not payload.is_active:
                must_revoke_sessions = True

        if next_role_ids is not None and next_role_names != current_role_names:
            await self._repo.set_user_roles(user.id, next_role_ids)
            must_revoke_sessions = True

        if payload.attributes_json is not None and payload.attributes_json != dict(
            user.attributes_json or {}
        ):
            user.attributes_json = dict(payload.attributes_json)
            must_revoke_sessions = True

        revoked = 0
        if must_revoke_sessions:
            revoked = await self._repo.revoke_all_user_sessions(user.id)

        await self._repo.commit()
        logger.info(
            "Governance user updated",
            extra={
                "actor_id": str(actor.user_id),
                "tenant_id": str(tenant_id),
                "target_user_id": str(user.id),
                "revoked_sessions": revoked,
            },
        )
        return await self._user_to_item(user)

    async def reset_password(
        self,
        user_id: uuid.UUID,
        payload: GovernanceResetPasswordRequest,
        *,
        actor: UserSecurityContext,
    ) -> GovernanceResetPasswordResponse:
        tenant_id = actor.effective_tenant_id
        user = await self._repo.get_user_by_id(user_id, tenant_id=tenant_id)
        if user is None:
            raise NotFoundError("User not found", code="USER_NOT_FOUND")
        roles_map = await self._repo.get_user_roles_map([user.id])
        target_roles = {rn for _, rn in roles_map.get(user.id, [])}
        if "super_admin" in target_roles and not actor.is_super_admin:
            raise ForbiddenError(
                "Tenant administrators cannot reset a platform super_admin password",
                code="PLATFORM_ROLE_FORBIDDEN",
            )
        user.password_hash = hash_password(payload.new_password)
        revoked = await self._repo.revoke_all_user_sessions(user.id)
        await self._repo.commit()
        logger.info(
            "Governance user password reset",
            extra={
                "actor_id": str(actor.user_id),
                "tenant_id": str(tenant_id),
                "target_user_id": str(user.id),
                "revoked_sessions": revoked,
            },
        )
        return GovernanceResetPasswordResponse(user_id=user.id, sessions_revoked=revoked, ok=True)

    async def list_roles(self, *, actor: UserSecurityContext) -> GovernanceRoleListResponse:
        include_platform = actor.is_super_admin and actor.effective_tenant_id == actor.tenant_id
        rows = await self._repo.list_roles_with_counts(
            tenant_id=actor.effective_tenant_id,
            include_platform_roles=include_platform,
        )
        return GovernanceRoleListResponse(
            items=[
                GovernanceRoleItem(
                    id=role.id,
                    name=role.name,
                    description=role.description,
                    scope=role.scope,
                    is_system=role.is_system,
                    member_count=cnt,
                    capabilities=compute_role_capabilities([role.name]),
                )
                for role, cnt in rows
            ]
        )

    async def get_options(self, *, tenant_id: uuid.UUID) -> GovernanceOptionsResponse:
        domains = await self._repo.list_domains(tenant_id=tenant_id)
        datasets = await self._repo.list_datasets_with_refs(tenant_id=tenant_id)
        return GovernanceOptionsResponse(
            domains=[
                GovernanceDomainOption(
                    id=d.id,
                    code=d.code,
                    name=d.name,
                    is_active=d.is_active,
                    egress_dlp_level=d.egress_dlp_level,
                )
                for d in domains
            ],
            datasets=[
                GovernanceDatasetOption(
                    id=ds.id,
                    code=ds.code,
                    name=ds.name,
                    domain_id=dom.id,
                    domain_code=dom.code,
                    domain_name=dom.name,
                    datasource_id=src.id,
                    datasource_name=src.name,
                    source_schema=ds.source_schema,
                    source_table=ds.source_table,
                    columns=[
                        str(c["name"]).strip()
                        for c in (ds.columns_json or [])
                        if isinstance(c, dict) and c.get("name")
                    ],
                    is_active=ds.is_active,
                )
                for ds, dom, src in datasets
            ],
        )

    # ------------------------------------------------------------------
    # Subject Resolution Helper
    # ------------------------------------------------------------------
    async def _validate_subject(
        self,
        subject_type: str,
        subject_id: uuid.UUID | None,
        *,
        tenant_id: uuid.UUID,
    ) -> None:
        if subject_type == "all":
            if subject_id is not None:
                raise BadRequestError(
                    "subject_id must be null when subject_type='all'",
                    code="INVALID_SUBJECT",
                )
            return
        if subject_id is None:
            raise BadRequestError(
                "subject_id is required for role/user scope",
                code="INVALID_SUBJECT",
            )
        if subject_type == "role":
            if await self._repo.get_role_by_id(subject_id) is None:
                raise NotFoundError("Target role not found", code="ROLE_NOT_FOUND")
        elif subject_type == "user":
            if await self._repo.get_user_by_id(subject_id, tenant_id=tenant_id) is None:
                raise NotFoundError("Target user not found", code="USER_NOT_FOUND")
        else:
            raise BadRequestError("Unsupported subject_type", code="INVALID_SUBJECT")

    async def _subject_names(
        self, rows: list[tuple[str, uuid.UUID | None]], *, tenant_id: uuid.UUID
    ) -> dict[tuple[str, uuid.UUID | None], str]:
        role_ids = {sid for st, sid in rows if st == "role" and sid is not None}
        user_ids = {sid for st, sid in rows if st == "user" and sid is not None}
        roles = await self._repo.get_roles_map(role_ids)
        users = await self._repo.get_users_map(user_ids, tenant_id=tenant_id)
        out: dict[tuple[str, uuid.UUID | None], str] = {}
        for st, sid in rows:
            if st == "all":
                out[(st, sid)] = "全部用户"
            elif st == "role" and sid is not None:
                role = roles.get(sid)
                out[(st, sid)] = role.name if role else str(sid)
            elif st == "user" and sid is not None:
                user = users.get(sid)
                out[(st, sid)] = f"{user.display_name} ({user.username})" if user else str(sid)
        return out

    # ------------------------------------------------------------------
    # Domain Permissions
    # ------------------------------------------------------------------
    async def list_domain_permissions(
        self,
        *,
        tenant_id: uuid.UUID,
        domain_id: uuid.UUID | None = None,
        subject_type: str | None = None,
        subject_id: uuid.UUID | None = None,
    ) -> DomainPermissionListResponse:
        rows = await self._repo.list_domain_permissions(
            tenant_id=tenant_id,
            domain_id=domain_id,
            subject_type=subject_type,
            subject_id=subject_id,
        )
        domains_map = await self._repo.get_domains_map(tenant_id=tenant_id)
        names_map = await self._subject_names(
            [(r.subject_type, r.subject_id) for r in rows], tenant_id=tenant_id
        )
        items: list[DomainPermissionItem] = []
        for r in rows:
            dom = domains_map.get(r.domain_id)
            if dom is None:
                continue
            items.append(
                DomainPermissionItem(
                    id=r.id,
                    domain_id=r.domain_id,
                    domain_code=dom.code,
                    domain_name=dom.name,
                    subject_type=r.subject_type,
                    subject_id=r.subject_id,
                    subject_name=names_map.get((r.subject_type, r.subject_id), str(r.subject_id)),
                    permission=r.permission,
                    is_active=r.is_active,
                    created_at=r.created_at,
                    updated_at=r.updated_at,
                )
            )
        return DomainPermissionListResponse(items=items)

    async def upsert_domain_permission(
        self,
        payload: DomainPermissionUpsertRequest,
        *,
        tenant_id: uuid.UUID,
    ) -> DomainPermissionItem:
        dom = await self._repo.get_domain_by_id(payload.domain_id, tenant_id=tenant_id)
        if dom is None:
            raise NotFoundError("Domain not found", code="DOMAIN_NOT_FOUND")
        await self._validate_subject(payload.subject_type, payload.subject_id, tenant_id=tenant_id)

        existing = await self._repo.find_domain_permission(
            tenant_id=tenant_id,
            domain_id=payload.domain_id,
            subject_type=payload.subject_type,
            subject_id=payload.subject_id,
        )
        if existing is None:
            existing = DomainPermission(
                tenant_id=tenant_id,
                domain_id=payload.domain_id,
                subject_type=payload.subject_type,
                subject_id=payload.subject_id,
                permission=payload.permission,
                is_active=payload.is_active,
            )
            await self._repo.add(existing)
        else:
            existing.permission = payload.permission
            existing.is_active = payload.is_active

        await self._repo.commit()
        names_map = await self._subject_names(
            [(existing.subject_type, existing.subject_id)], tenant_id=tenant_id
        )
        return DomainPermissionItem(
            id=existing.id,
            domain_id=existing.domain_id,
            domain_code=dom.code,
            domain_name=dom.name,
            subject_type=existing.subject_type,
            subject_id=existing.subject_id,
            subject_name=names_map.get(
                (existing.subject_type, existing.subject_id), str(existing.subject_id)
            ),
            permission=existing.permission,
            is_active=existing.is_active,
            created_at=existing.created_at,
            updated_at=existing.updated_at,
        )

    async def batch_upsert_domain_permissions(
        self,
        payload: DomainPermissionBatchPutRequest,
        *,
        tenant_id: uuid.UUID,
    ) -> DomainPermissionListResponse:
        for item in payload.items:
            dom = await self._repo.get_domain_by_id(item.domain_id, tenant_id=tenant_id)
            if dom is None:
                raise NotFoundError("Domain not found", code="DOMAIN_NOT_FOUND")
            await self._validate_subject(item.subject_type, item.subject_id, tenant_id=tenant_id)
            existing = await self._repo.find_domain_permission(
                tenant_id=tenant_id,
                domain_id=item.domain_id,
                subject_type=item.subject_type,
                subject_id=item.subject_id,
            )
            if existing is None:
                await self._repo.add(
                    DomainPermission(
                        tenant_id=tenant_id,
                        domain_id=item.domain_id,
                        subject_type=item.subject_type,
                        subject_id=item.subject_id,
                        permission=item.permission,
                        is_active=item.is_active,
                    )
                )
            else:
                existing.permission = item.permission
                existing.is_active = item.is_active
        await self._repo.commit()
        return await self.list_domain_permissions(tenant_id=tenant_id)

    async def delete_domain_permission(self, perm_id: uuid.UUID, *, tenant_id: uuid.UUID) -> None:
        perm = await self._repo.get_domain_permission_by_id(perm_id, tenant_id=tenant_id)
        if perm is None:
            raise NotFoundError("Domain permission not found", code="PERMISSION_NOT_FOUND")
        await self._repo.delete(perm)
        await self._repo.commit()

    # ------------------------------------------------------------------
    # RLS Policies
    # ------------------------------------------------------------------
    async def list_rls_policies(
        self,
        *,
        tenant_id: uuid.UUID,
        dataset_id: uuid.UUID | None = None,
        is_active: bool | None = None,
    ) -> RLSPolicyListResponse:
        rows = await self._repo.list_rls_policies(
            tenant_id=tenant_id, dataset_id=dataset_id, is_active=is_active
        )
        ds_triples = {
            ds.id: (ds, dom)
            for ds, dom, _ in await self._repo.list_datasets_with_refs(tenant_id=tenant_id)
        }
        names_map = await self._subject_names(
            [(r.subject_type, r.subject_id) for r in rows], tenant_id=tenant_id
        )
        items: list[RLSPolicyItem] = []
        for r in rows:
            pair = ds_triples.get(r.dataset_id)
            if pair is None:
                continue
            ds, dom = pair
            items.append(
                RLSPolicyItem(
                    id=r.id,
                    dataset_id=r.dataset_id,
                    dataset_code=ds.code,
                    dataset_name=ds.name,
                    domain_id=dom.id,
                    domain_code=dom.code,
                    name=r.name,
                    description=r.description,
                    subject_type=r.subject_type,
                    subject_id=r.subject_id,
                    subject_name=names_map.get((r.subject_type, r.subject_id), str(r.subject_id)),
                    predicate_json=dict(r.predicate_json or {}),
                    priority=r.priority,
                    is_active=r.is_active,
                    created_at=r.created_at,
                    updated_at=r.updated_at,
                )
            )
        return RLSPolicyListResponse(items=items)

    async def create_rls_policy(
        self, payload: RLSPolicyCreate, *, tenant_id: uuid.UUID
    ) -> RLSPolicyItem:
        ds = await self._repo.get_dataset_by_id(payload.dataset_id, tenant_id=tenant_id)
        if ds is None:
            raise NotFoundError("Dataset not found", code="DATASET_NOT_FOUND")
        await self._validate_subject(payload.subject_type, payload.subject_id, tenant_id=tenant_id)

        policy = RLSPolicy(
            tenant_id=tenant_id,
            dataset_id=payload.dataset_id,
            name=payload.name.strip(),
            description=payload.description.strip(),
            subject_type=payload.subject_type,
            subject_id=payload.subject_id,
            predicate_json=payload.predicate.to_storage_dict(),
            priority=payload.priority,
            is_active=payload.is_active,
        )
        await self._repo.add(policy)
        await self._repo.commit()
        dom = await self._repo.get_domain_by_id(ds.domain_id, tenant_id=tenant_id)
        names_map = await self._subject_names(
            [(policy.subject_type, policy.subject_id)], tenant_id=tenant_id
        )
        return RLSPolicyItem(
            id=policy.id,
            dataset_id=policy.dataset_id,
            dataset_code=ds.code,
            dataset_name=ds.name,
            domain_id=ds.domain_id,
            domain_code=dom.code if dom else "",
            name=policy.name,
            description=policy.description,
            subject_type=policy.subject_type,
            subject_id=policy.subject_id,
            subject_name=names_map.get((policy.subject_type, policy.subject_id), "全部用户"),
            predicate_json=dict(policy.predicate_json or {}),
            priority=policy.priority,
            is_active=policy.is_active,
            created_at=policy.created_at,
            updated_at=policy.updated_at,
        )

    async def update_rls_policy(
        self, policy_id: uuid.UUID, payload: RLSPolicyUpdate, *, tenant_id: uuid.UUID
    ) -> RLSPolicyItem:
        policy = await self._repo.get_rls_policy_by_id(policy_id, tenant_id=tenant_id)
        if policy is None:
            raise NotFoundError("RLS policy not found", code="POLICY_NOT_FOUND")

        next_type = payload.subject_type or policy.subject_type
        next_sid = (
            None
            if next_type == "all"
            else (payload.subject_id if payload.subject_id is not None else policy.subject_id)
        )
        await self._validate_subject(next_type, next_sid, tenant_id=tenant_id)

        if payload.name is not None:
            policy.name = payload.name.strip()
        if payload.description is not None:
            policy.description = payload.description.strip()
        policy.subject_type = next_type
        policy.subject_id = next_sid
        if payload.predicate is not None:
            policy.predicate_json = payload.predicate.to_storage_dict()
        if payload.priority is not None:
            policy.priority = payload.priority
        if payload.is_active is not None:
            policy.is_active = payload.is_active

        await self._repo.commit()
        ds = await self._repo.get_dataset_by_id(policy.dataset_id, tenant_id=tenant_id)
        dom = await self._repo.get_domain_by_id(ds.domain_id, tenant_id=tenant_id) if ds else None
        names_map = await self._subject_names(
            [(policy.subject_type, policy.subject_id)], tenant_id=tenant_id
        )
        return RLSPolicyItem(
            id=policy.id,
            dataset_id=policy.dataset_id,
            dataset_code=ds.code if ds else "",
            dataset_name=ds.name if ds else "",
            domain_id=ds.domain_id if ds else uuid.UUID(int=0),
            domain_code=dom.code if dom else "",
            name=policy.name,
            description=policy.description,
            subject_type=policy.subject_type,
            subject_id=policy.subject_id,
            subject_name=names_map.get((policy.subject_type, policy.subject_id), "全部用户"),
            predicate_json=dict(policy.predicate_json or {}),
            priority=policy.priority,
            is_active=policy.is_active,
            created_at=policy.created_at,
            updated_at=policy.updated_at,
        )

    async def delete_rls_policy(self, policy_id: uuid.UUID, *, tenant_id: uuid.UUID) -> None:
        policy = await self._repo.get_rls_policy_by_id(policy_id, tenant_id=tenant_id)
        if policy is None:
            raise NotFoundError("RLS policy not found", code="POLICY_NOT_FOUND")
        await self._repo.delete(policy)
        await self._repo.commit()

    # ------------------------------------------------------------------
    # CLS Policies
    # ------------------------------------------------------------------
    async def list_cls_policies(
        self,
        *,
        tenant_id: uuid.UUID,
        dataset_id: uuid.UUID | None = None,
        is_active: bool | None = None,
    ) -> CLSPolicyListResponse:
        rows = await self._repo.list_cls_policies(
            tenant_id=tenant_id, dataset_id=dataset_id, is_active=is_active
        )
        ds_triples = {
            ds.id: (ds, dom)
            for ds, dom, _ in await self._repo.list_datasets_with_refs(tenant_id=tenant_id)
        }
        names_map = await self._subject_names(
            [(r.subject_type, r.subject_id) for r in rows], tenant_id=tenant_id
        )
        items: list[CLSPolicyItem] = []
        for r in rows:
            pair = ds_triples.get(r.dataset_id)
            if pair is None:
                continue
            ds, dom = pair
            action: CLSAction = (
                r.action  # type: ignore[assignment]
                if r.action in ("deny", "mask_hash", "mask_partial", "allow")
                else "mask_partial"
            )
            items.append(
                CLSPolicyItem(
                    id=r.id,
                    dataset_id=r.dataset_id,
                    dataset_code=ds.code,
                    dataset_name=ds.name,
                    domain_id=dom.id,
                    domain_code=dom.code,
                    column_name=r.column_name,
                    subject_type=r.subject_type,
                    subject_id=r.subject_id,
                    subject_name=names_map.get((r.subject_type, r.subject_id), "全部用户"),
                    action=action,
                    mask_config_json=dict(r.mask_config_json or {}),
                    is_active=r.is_active,
                    created_at=r.created_at,
                    updated_at=r.updated_at,
                )
            )
        return CLSPolicyListResponse(items=items)

    async def create_cls_policy(
        self, payload: CLSPolicyCreate, *, tenant_id: uuid.UUID
    ) -> CLSPolicyItem:
        ds = await self._repo.get_dataset_by_id(payload.dataset_id, tenant_id=tenant_id)
        if ds is None:
            raise NotFoundError("Dataset not found", code="DATASET_NOT_FOUND")
        await self._validate_subject(payload.subject_type, payload.subject_id, tenant_id=tenant_id)

        policy = CLSPolicy(
            tenant_id=tenant_id,
            dataset_id=payload.dataset_id,
            column_name=payload.column_name,
            subject_type=payload.subject_type,
            subject_id=payload.subject_id,
            action=payload.action,
            mask_config_json=payload.mask_config.model_dump()
            if payload.action == "mask_partial"
            else {},
            is_active=payload.is_active,
        )
        await self._repo.add(policy)
        await self._repo.commit()
        dom = await self._repo.get_domain_by_id(ds.domain_id, tenant_id=tenant_id)
        names_map = await self._subject_names(
            [(policy.subject_type, policy.subject_id)], tenant_id=tenant_id
        )
        return CLSPolicyItem(
            id=policy.id,
            dataset_id=policy.dataset_id,
            dataset_code=ds.code,
            dataset_name=ds.name,
            domain_id=ds.domain_id,
            domain_code=dom.code if dom else "",
            column_name=policy.column_name,
            subject_type=policy.subject_type,
            subject_id=policy.subject_id,
            subject_name=names_map.get((policy.subject_type, policy.subject_id), "全部用户"),
            action=policy.action,
            mask_config_json=dict(policy.mask_config_json or {}),
            is_active=policy.is_active,
            created_at=policy.created_at,
            updated_at=policy.updated_at,
        )

    async def update_cls_policy(
        self, policy_id: uuid.UUID, payload: CLSPolicyUpdate, *, tenant_id: uuid.UUID
    ) -> CLSPolicyItem:
        policy = await self._repo.get_cls_policy_by_id(policy_id, tenant_id=tenant_id)
        if policy is None:
            raise NotFoundError("CLS policy not found", code="POLICY_NOT_FOUND")

        next_type = payload.subject_type or policy.subject_type
        next_sid = (
            None
            if next_type == "all"
            else (payload.subject_id if payload.subject_id is not None else policy.subject_id)
        )
        await self._validate_subject(next_type, next_sid, tenant_id=tenant_id)

        if payload.column_name is not None:
            policy.column_name = payload.column_name
        policy.subject_type = next_type
        policy.subject_id = next_sid
        if payload.action is not None:
            policy.action = payload.action
        if payload.mask_config is not None:
            policy.mask_config_json = (
                payload.mask_config.model_dump() if policy.action == "mask_partial" else {}
            )
        if payload.is_active is not None:
            policy.is_active = payload.is_active

        await self._repo.commit()
        ds = await self._repo.get_dataset_by_id(policy.dataset_id, tenant_id=tenant_id)
        dom = await self._repo.get_domain_by_id(ds.domain_id, tenant_id=tenant_id) if ds else None
        names_map = await self._subject_names(
            [(policy.subject_type, policy.subject_id)], tenant_id=tenant_id
        )
        return CLSPolicyItem(
            id=policy.id,
            dataset_id=policy.dataset_id,
            dataset_code=ds.code if ds else "",
            dataset_name=ds.name if ds else "",
            domain_id=ds.domain_id if ds else uuid.UUID(int=0),
            domain_code=dom.code if dom else "",
            column_name=policy.column_name,
            subject_type=policy.subject_type,
            subject_id=policy.subject_id,
            subject_name=names_map.get((policy.subject_type, policy.subject_id), "全部用户"),
            action=policy.action,
            mask_config_json=dict(policy.mask_config_json or {}),
            is_active=policy.is_active,
            created_at=policy.created_at,
            updated_at=policy.updated_at,
        )

    async def delete_cls_policy(self, policy_id: uuid.UUID, *, tenant_id: uuid.UUID) -> None:
        policy = await self._repo.get_cls_policy_by_id(policy_id, tenant_id=tenant_id)
        if policy is None:
            raise NotFoundError("CLS policy not found", code="POLICY_NOT_FOUND")
        await self._repo.delete(policy)
        await self._repo.commit()

    # ------------------------------------------------------------------
    # Effective Access Preview (real SqlGlotQueryGuardrail simulation)
    # ------------------------------------------------------------------
    async def preview_effective_access(
        self,
        payload: EffectiveAccessPreviewRequest,
        *,
        tenant_id: uuid.UUID,
    ) -> EffectiveAccessPreviewResponse:
        user = await self._repo.get_user_by_id(payload.user_id, tenant_id=tenant_id)
        if user is None:
            raise NotFoundError("Target user not found", code="USER_NOT_FOUND")

        roles_map = await self._repo.get_user_roles_map([user.id])
        role_pairs = roles_map.get(user.id, [])
        role_ids = [rid for rid, _ in role_pairs]
        role_id_set = set(role_ids)
        role_names = [rn for _, rn in role_pairs]
        is_admin = "admin" in role_names or "super_admin" in role_names

        domains = await self._repo.list_domains(tenant_id=tenant_id)
        perm_map = await self._repo.get_user_effective_domains(
            tenant_id=tenant_id, user_id=user.id, role_ids=role_ids
        )
        accessible_domains: list[EffectiveDomainAccessItem] = []
        allowed_domain_ids: list[uuid.UUID] = []
        for dom in domains:
            if not dom.is_active:
                continue
            if is_admin:
                accessible_domains.append(
                    EffectiveDomainAccessItem(
                        id=dom.id, code=dom.code, name=dom.name, access="admin"
                    )
                )
                allowed_domain_ids.append(dom.id)
            elif dom.id in perm_map:
                level = "manage" if perm_map[dom.id] == "manage" else "read"
                accessible_domains.append(
                    EffectiveDomainAccessItem(id=dom.id, code=dom.code, name=dom.name, access=level)
                )
                allowed_domain_ids.append(dom.id)

        user_ctx = UserSecurityContext(
            user_id=user.id,
            tenant_id=user.tenant_id,
            username=user.username,
            email=user.email,
            roles=role_names,
            attributes_json=dict(user.attributes_json or {}),
            allowed_domain_ids=allowed_domain_ids,
        )

        dataset: Dataset | None = None
        if payload.dataset_id is not None:
            dataset = await self._repo.get_dataset_by_id(payload.dataset_id, tenant_id=tenant_id)
            if dataset is None:
                raise NotFoundError("Dataset not found", code="DATASET_NOT_FOUND")
        elif payload.domain_id is not None or payload.table_ref:
            all_ds = await self._repo.list_datasets_with_refs(tenant_id=tenant_id)
            norm_ref = (payload.table_ref or "").strip().strip('"`').lower()
            for ds, _, _ in all_ds:
                if payload.domain_id is not None and ds.domain_id != payload.domain_id:
                    continue
                if norm_ref:
                    tbl = ds.source_table.lower()
                    full = f"{ds.source_schema.lower()}.{tbl}" if ds.source_schema else tbl
                    if norm_ref not in {ds.code.lower(), tbl, full, ds.name.lower()}:
                        continue
                dataset = ds
                break

        if dataset is None:
            return EffectiveAccessPreviewResponse(
                user_id=user.id,
                username=user.username,
                display_name=user.display_name,
                is_active=user.is_active,
                roles=role_names,
                attributes_json=dict(user.attributes_json or {}),
                accessible_domains=accessible_domains,
                target_domain_accessible=(
                    is_admin or (payload.domain_id in allowed_domain_ids)
                    if payload.domain_id
                    else False
                ),
            )

        target_domain_accessible = is_admin or (dataset.domain_id in allowed_domain_ids)
        datasource = await self._repo.get_datasource_by_id(
            dataset.datasource_id, tenant_id=tenant_id
        )
        dialect = normalize_dialect(datasource.engine_type if datasource else "postgres")
        table_ref = (
            f"{dataset.source_schema}.{dataset.source_table}"
            if dataset.source_schema and dataset.source_schema.strip()
            else dataset.source_table
        )
        quoted_table = (
            f"{_quote_ident(dataset.source_schema, dialect)}."
            f"{_quote_ident(dataset.source_table, dialect)}"
            if dataset.source_schema and dataset.source_schema.strip()
            else _quote_ident(dataset.source_table, dialect)
        )

        def _applies(subject_type: str, subject_id: uuid.UUID | None) -> bool:
            if subject_type == "all":
                return True
            if subject_type == "user" and subject_id == user.id:
                return True
            return subject_type == "role" and subject_id is not None and subject_id in role_id_set

        # Gather RLS policies
        all_rls = await self._repo.list_rls_policies(
            tenant_id=tenant_id, dataset_id=dataset.id, is_active=True
        )
        matched_rls_items: list[EffectiveRLSMatchItem] = []
        rls_rules: list[RLSPredicateRule] = []
        for r in all_rls:
            if not _applies(r.subject_type, r.subject_id):
                continue
            pred = dict(r.predicate_json or {})
            bypass_roles = [str(x) for x in (pred.get("bypass_roles") or [])]
            if bypass_roles and user_ctx.has_any_role(bypass_roles):
                matched_rls_items.append(
                    EffectiveRLSMatchItem(
                        policy_id=r.id,
                        name=r.name,
                        subject_type=r.subject_type,
                        predicate_json=pred,
                        priority=r.priority,
                        status="bypassed",
                        detail=f"角色命中 bypass_roles ({', '.join(bypass_roles)})",
                    )
                )
            else:
                attr_key = str(pred.get("attr_key") or "").strip()
                has_attr_value = (not attr_key) or (
                    attr_key in user_ctx.attributes_json
                    and user_ctx.attributes_json[attr_key] not in (None, [], "")
                )
                matched_rls_items.append(
                    EffectiveRLSMatchItem(
                        policy_id=r.id,
                        name=r.name,
                        subject_type=r.subject_type,
                        predicate_json=pred,
                        priority=r.priority,
                        status="applied" if has_attr_value else "fail_closed",
                        detail=(
                            f"注入 {pred.get('column')} {pred.get('op')} @{attr_key}"
                            if attr_key and has_attr_value
                            else f"缺失属性 '{attr_key}'，触发 fail-closed (1=0)"
                            if attr_key
                            else f"注入静态条件 {pred.get('column')} {pred.get('op')}"
                        ),
                    )
                )
            rls_rules.append(RLSPredicateRule(policy_name=r.name, predicate_json=pred))

        # Gather CLS policies & build per-column summary
        all_cls = await self._repo.list_cls_policies(
            tenant_id=tenant_id, dataset_id=dataset.id, is_active=True
        )
        known_cols: list[str] = [
            str(c["name"]).strip()
            for c in (dataset.columns_json or [])
            if isinstance(c, dict) and c.get("name")
        ]
        # Include any policy column names not listed in columns_json
        seen_lower = {c.lower() for c in known_cols}
        for c in all_cls:
            if c.column_name.lower() not in seen_lower:
                known_cols.append(c.column_name)
                seen_lower.add(c.column_name.lower())

        cls_rules: list[CLSRule] = []
        col_policy_ids: dict[str, list[uuid.UUID]] = {}
        col_effective: dict[str, tuple[CLSAction, dict[str, Any]]] = {}
        for c in all_cls:
            if not _applies(c.subject_type, c.subject_id):
                continue
            action: CLSAction = (
                c.action  # type: ignore[assignment]
                if c.action in ("deny", "mask_hash", "mask_partial", "allow")
                else "mask_partial"
            )
            cfg = dict(c.mask_config_json or {})
            cls_rules.append(
                CLSRule(column_name=c.column_name, action=action, mask_config_json=cfg)
            )
            key = c.column_name.lower()
            col_policy_ids.setdefault(key, []).append(c.id)
            prev = col_effective.get(key)
            if prev is None or _CLS_SEVERITY[action] >= _CLS_SEVERITY[prev[0]]:
                col_effective[key] = (action, cfg)

        column_policies: list[EffectiveColumnCLSItem] = []
        visible_cols: list[str] = []
        for col_name in known_cols:
            key = col_name.lower()
            eff_action, eff_cfg = col_effective.get(key, ("allow", {}))
            if eff_action != "deny":
                visible_cols.append(col_name)
            column_policies.append(
                EffectiveColumnCLSItem(
                    column_name=col_name,
                    action=eff_action,
                    matched_policy_ids=col_policy_ids.get(key, []),
                    mask_config_json=eff_cfg,
                    description=_CLS_DESCRIPTIONS[eff_action],
                )
            )

        sample_sql: str | None = None
        guarded_sql: str | None = None
        fail_closed_triggered = any(m.status == "fail_closed" for m in matched_rls_items)
        warnings: list[str] = []
        applied_rls: list[str] = []
        applied_cls: list[str] = []
        guard_err_code: str | None = None
        guard_err_detail: str | None = None

        if not visible_cols:
            guard_err_code = "CLS_ALL_COLUMNS_DENIED"
            guard_err_detail = "所有列均被 CLS 策略禁访，无法生成查询 SQL"
        else:
            select_list = ", ".join(_quote_ident(c, dialect) for c in visible_cols)
            sample_sql = f"SELECT {select_list} FROM {quoted_table} LIMIT 50"  # noqa: S608
            guard_cfg = DatasetGuardConfig(
                dataset_id=dataset.id,
                datasource_id=dataset.datasource_id,
                dialect=dialect,
                allowed_tables=[quoted_table],
                allowed_columns=[_quote_ident(c, dialect) for c in visible_cols],
                default_time_column=dataset.default_time_column,
                allow_track2_sql=bool(dataset.allow_track2_sql),
                max_rows=50,
                rls_rules=rls_rules,
                cls_rules=cls_rules,
            )
            try:
                res = self._guardrail.validate_and_rewrite(
                    sample_sql,
                    user_ctx=user_ctx,
                    dataset_cfg=guard_cfg,
                    source_dialect=dialect,
                )
                guarded_sql = res.guarded_sql
                applied_rls = res.applied_rls_policies
                applied_cls = res.applied_cls_columns
                warnings = res.warnings
                if any("fail-closed" in w.lower() or "1=0" in w for w in warnings):
                    fail_closed_triggered = True
            except QueryGuardError as exc:
                guard_err_code = exc.reason_code
                guard_err_detail = exc.detail

        if not user.is_active:
            warnings.append("目标用户当前处于禁用状态，无法登录或使用旧会话。")
        if not target_domain_accessible:
            warnings.append("目标用户未获该数据集所属主题域授权，真实问数与浏览将被 403 拦截。")

        return EffectiveAccessPreviewResponse(
            user_id=user.id,
            username=user.username,
            display_name=user.display_name,
            is_active=user.is_active,
            roles=role_names,
            attributes_json=dict(user.attributes_json or {}),
            accessible_domains=accessible_domains,
            target_domain_accessible=target_domain_accessible,
            dataset_id=dataset.id,
            dataset_code=dataset.code,
            dataset_name=dataset.name,
            table_ref=table_ref,
            dialect=dialect,
            sample_sql=sample_sql,
            guarded_sql=guarded_sql,
            fail_closed_triggered=fail_closed_triggered,
            applied_rls_policies=applied_rls,
            applied_cls_columns=applied_cls,
            matched_rls_policies=matched_rls_items,
            column_policies=column_policies,
            warnings=warnings,
            guardrail_error_code=guard_err_code,
            guardrail_error_detail=guard_err_detail,
        )
