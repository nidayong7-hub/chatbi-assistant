"""Domain authentication service (strictly decoupled from FastAPI HTTP objects)."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select

from app.core.config import Settings
from app.core.errors import BadRequestError, ForbiddenError, NotFoundError, UnauthorizedError
from app.core.security import (
    create_access_token,
    decode_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    password_needs_rehash,
    verify_password,
)
from app.db.models import Domain
from app.db.models.auth import User
from app.db.models.governance import CLSPolicy, RLSPolicy
from app.db.models.tenant import Tenant
from app.modules.access.engine import build_context, merge_protections, operations, rules_for
from app.modules.access.models import Config
from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import (
    MyColumnProtectionItem,
    MyDatasetPermissionSummary,
    MyDomainAccessItem,
    MyPermissionsResponse,
    TokenResponse,
    UserProfile,
)
from app.modules.query_guard.contracts import CLSRule, UserSecurityContext

logger = logging.getLogger("app.auth")

_CLS_SEVERITY: dict[str, int] = {
    "allow": 0,
    "mask_partial": 1,
    "mask_hash": 2,
    "deny": 3,
}

_CLS_LABELS: dict[str, str] = {
    "mask_partial": "部分掩码脱敏",
    "mask_hash": "哈希脱敏",
    "deny": "禁访拦截",
}


def _format_attr_value(val: Any) -> str:
    if isinstance(val, list):
        return "、".join(str(v) for v in val)
    return str(val)


@dataclass(frozen=True, slots=True)
class AuthSessionResult:
    """Result returned by login / refresh containing API response plus raw cookie token."""

    response: TokenResponse
    refresh_token: str


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def compute_role_capabilities(roles: list[str] | tuple[str, ...]) -> list[str]:
    """Derive deterministic UI/API capability codes from canonical role names."""
    return sorted({op for role in roles for op in operations(Config(), role)})


def _bypass_matches(ctx: UserSecurityContext, bypass_roles_raw: list[Any]) -> bool:
    lower_set = {str(r).lower() for r in bypass_roles_raw if r is not None}
    if not lower_set:
        return False
    lower_roles = [r.lower() for r in ctx.roles]
    if ctx.is_super_admin and "admin" in lower_set:
        return True
    return any(r in lower_set for r in lower_roles)


class AuthService:
    """Handles password login, refresh token rotation, logout, and security context building."""

    def __init__(self, repo: AuthRepository, settings: Settings) -> None:
        self._repo = repo
        self._settings = settings

    async def _require_active_tenant(self, tenant_id: uuid.UUID) -> Tenant:
        tenant = await self._repo.get_tenant_by_id(tenant_id)
        if tenant is None or tenant.status != "active":
            raise ForbiddenError(
                "Tenant is suspended or inactive",
                code="TENANT_SUSPENDED",
            )
        return tenant

    @staticmethod
    def _to_profile(
        user: User,
        tenant: Tenant,
        roles: list[str],
        *,
        acting_tenant: Tenant | None = None,
        allowed_domain_ids: list[uuid.UUID] | None = None,
        allowed_domain_codes: list[str] | None = None,
    ) -> UserProfile:
        role_set = {r.lower() for r in roles}
        is_delegated = acting_tenant is not None and acting_tenant.id != tenant.id
        return UserProfile(
            id=user.id,
            tenant_id=tenant.id,
            tenant_code=tenant.code,
            tenant_name=tenant.name,
            tenant_status=tenant.status,
            acting_tenant_id=acting_tenant.id if is_delegated and acting_tenant else None,
            acting_tenant_code=acting_tenant.code if is_delegated and acting_tenant else None,
            acting_tenant_name=acting_tenant.name if is_delegated and acting_tenant else None,
            is_super_admin="super_admin" in role_set,
            email=user.email,
            username=user.username,
            display_name=user.display_name,
            is_active=user.is_active,
            roles=roles,
            attributes_json=dict(user.attributes_json or {}),
            allowed_domain_ids=list(allowed_domain_ids or []),
            allowed_domain_codes=list(allowed_domain_codes or []),
            capabilities=compute_role_capabilities(roles),
            last_login_at=user.last_login_at,
        )

    async def _build_profile(
        self,
        user: User,
        tenant: Tenant,
        roles: list[str],
        *,
        effective_tenant_id: uuid.UUID | None = None,
    ) -> UserProfile:
        requested = (
            effective_tenant_id
            if effective_tenant_id is not None and effective_tenant_id != tenant.id
            else None
        )
        ctx = await self.security_context(user.id, requested_tenant_id=requested)
        scope_tenant_id = ctx.effective_tenant_id
        acting_tenant = tenant
        if scope_tenant_id != tenant.id:
            target = await self._repo.get_tenant_by_id(scope_tenant_id)
            if target is not None:
                acting_tenant = target
        codes = await self._repo.get_allowed_domain_codes(
            tenant_id=scope_tenant_id,
            is_admin=False,
            allowed_domain_ids=ctx.allowed_domain_ids,
        )
        profile = self._to_profile(
            user,
            tenant,
            roles,
            acting_tenant=acting_tenant,
            allowed_domain_ids=ctx.allowed_domain_ids,
            allowed_domain_codes=codes,
        )
        profile.capabilities = ctx.capabilities or []
        profile.access_revision = ctx.revision
        profile.organizations = ctx.organizations
        profile.properties = ctx.properties
        return profile

    async def _issue_session(
        self,
        user: User,
        tenant: Tenant,
        roles: list[str],
    ) -> AuthSessionResult:
        raw_refresh = generate_refresh_token()
        refresh_expires_at = datetime.now(tz=UTC) + timedelta(
            days=self._settings.refresh_token_expire_days
        )
        refresh_record = await self._repo.save_refresh_token(
            tenant_id=tenant.id,
            user_id=user.id,
            token_hash=hash_refresh_token(raw_refresh),
            expires_at=refresh_expires_at,
        )
        access_token, expires_in = create_access_token(
            user_id=user.id,
            roles=roles,
            secret_key=self._settings.jwt_secret_key,
            algorithm=self._settings.jwt_algorithm,
            expires_minutes=self._settings.access_token_expire_minutes,
            sid=refresh_record.id,
            tenant_id=tenant.id,
        )
        profile = await self._build_profile(user, tenant, roles)
        return AuthSessionResult(
            response=TokenResponse(
                access_token=access_token,
                expires_in=expires_in,
                user=profile,
            ),
            refresh_token=raw_refresh,
        )

    async def login(self, *, username: str, password: str) -> AuthSessionResult:
        user = await self._repo.get_user_by_identifier(username)
        if user is None or not verify_password(password, user.password_hash):
            logger.warning("Failed login attempt", extra={"username": username.strip()})
            raise UnauthorizedError("Invalid username or password", code="INVALID_CREDENTIALS")

        if not user.is_active:
            logger.warning("Inactive user login attempt", extra={"user_id": str(user.id)})
            raise UnauthorizedError("Account is disabled", code="ACCOUNT_DISABLED")

        tenant = await self._require_active_tenant(user.tenant_id)

        if password_needs_rehash(user.password_hash):
            user.password_hash = hash_password(password)

        await self._repo.update_last_login(user, datetime.now(tz=UTC))
        roles = await self._repo.get_user_roles(user.id)
        session_result = await self._issue_session(user, tenant, roles)
        await self._repo.commit()

        logger.info(
            "User logged in",
            extra={"user_id": str(user.id), "tenant_id": str(tenant.id), "roles": roles},
        )
        return session_result

    async def refresh(self, *, raw_refresh_token: str | None) -> AuthSessionResult:
        if not raw_refresh_token:
            raise UnauthorizedError("Missing refresh token cookie", code="MISSING_REFRESH_TOKEN")

        token_hash = hash_refresh_token(raw_refresh_token)
        stored = await self._repo.get_refresh_token_by_hash(token_hash)
        if stored is None:
            raise UnauthorizedError("Invalid refresh token", code="INVALID_REFRESH_TOKEN")

        now = datetime.now(tz=UTC)
        if stored.revoked_at is not None:
            # Reuse detection: revoke all active sessions for this user.
            logger.warning(
                "Revoked refresh token reused; revoking all sessions",
                extra={"user_id": str(stored.user_id)},
            )
            await self._repo.revoke_all_user_refresh_tokens(stored.user_id)
            await self._repo.commit()
            raise UnauthorizedError("Refresh token has been revoked", code="REFRESH_TOKEN_REUSED")

        if _ensure_utc(stored.expires_at) <= now:
            await self._repo.revoke_refresh_token(stored)
            await self._repo.commit()
            raise UnauthorizedError("Refresh token has expired", code="REFRESH_TOKEN_EXPIRED")

        user = await self._repo.get_user_by_id(stored.user_id)
        if user is None or not user.is_active:
            await self._repo.revoke_refresh_token(stored)
            await self._repo.commit()
            raise UnauthorizedError("User is inactive or missing", code="ACCOUNT_DISABLED")

        tenant = await self._repo.get_tenant_by_id(user.tenant_id)
        if tenant is None or tenant.status != "active":
            await self._repo.revoke_refresh_token(stored)
            await self._repo.commit()
            raise ForbiddenError("Tenant is suspended or inactive", code="TENANT_SUSPENDED")

        roles = await self._repo.get_user_roles(user.id)
        new_session = await self._issue_session(user, tenant, roles)
        await self._repo.revoke_refresh_token(
            stored,
            replaced_by_hash=hash_refresh_token(new_session.refresh_token),
        )
        await self._repo.commit()
        return new_session

    async def logout(self, *, raw_refresh_token: str | None) -> None:
        if not raw_refresh_token:
            return
        token_hash = hash_refresh_token(raw_refresh_token)
        stored = await self._repo.get_refresh_token_by_hash(token_hash)
        if stored is not None and stored.revoked_at is None:
            await self._repo.revoke_refresh_token(stored)
            await self._repo.commit()

    async def authenticate_access_token(
        self,
        access_token: str,
        *,
        requested_tenant_id: uuid.UUID | None = None,
    ) -> UserSecurityContext:
        claims = decode_access_token(
            access_token,
            secret_key=self._settings.jwt_secret_key,
            algorithm=self._settings.jwt_algorithm,
        )
        return await self.security_context(
            claims.user_id,
            sid=claims.sid,
            token_tenant_id=claims.tenant_id,
            requested_tenant_id=requested_tenant_id,
        )

    async def security_context(
        self,
        user_id: uuid.UUID,
        *,
        sid: uuid.UUID | None = None,
        token_tenant_id: uuid.UUID | None = None,
        requested_tenant_id: uuid.UUID | None = None,
    ) -> UserSecurityContext:
        user = await self._repo.get_user_by_id(user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("User is inactive or missing", code="ACCOUNT_DISABLED")
        if token_tenant_id is not None and token_tenant_id != user.tenant_id:
            logger.warning(
                "Rejected JWT with mismatched tid claim",
                extra={
                    "user_id": str(user.id),
                    "token_tid": str(token_tenant_id),
                    "user_tid": str(user.tenant_id),
                },
            )
            raise UnauthorizedError(
                "Access token tenant claim does not match account",
                code="INVALID_TOKEN",
            )
        tenant = await self._require_active_tenant(user.tenant_id)
        if sid is not None:
            session_active = await self._repo.is_refresh_token_active(sid, user.id)
            if not session_active:
                raise UnauthorizedError(
                    "Session has been revoked; please sign in again",
                    code="SESSION_REVOKED",
                )
        roles = await self._repo.get_user_roles(user.id)
        role_ids = await self._repo.get_user_role_ids(user.id)
        role_set = {r.lower() for r in roles}
        is_super = "super_admin" in role_set

        acting_tenant = tenant
        if requested_tenant_id is not None and requested_tenant_id != tenant.id:
            if not is_super:
                raise ForbiddenError(
                    "Cross-tenant access is forbidden",
                    code="CROSS_TENANT_FORBIDDEN",
                )
            target_tenant = await self._repo.get_tenant_by_id(requested_tenant_id)
            if target_tenant is None:
                raise NotFoundError("Target tenant not found", code="TENANT_NOT_FOUND")
            if target_tenant.status != "active":
                raise ForbiddenError(
                    "Target tenant is suspended or archived",
                    code="TENANT_SUSPENDED",
                )
            acting_tenant = target_tenant
            logger.info(
                "Super admin switched acting tenant context",
                extra={
                    "actor_user_id": str(user.id),
                    "home_tenant_id": str(tenant.id),
                    "home_tenant_code": tenant.code,
                    "acting_tenant_id": str(acting_tenant.id),
                    "acting_tenant_code": acting_tenant.code,
                },
            )

        if is_super:
            allowed_domains = await self._repo.get_all_active_domain_ids(tenant_id=acting_tenant.id)
        else:
            allowed_domains = await self._repo.get_allowed_domain_ids(
                user.id,
                role_ids,
                tenant_id=acting_tenant.id,
            )
        ctx = await build_context(
            self._repo.session,
            user,
            roles,
            allowed_domains,
            home_tenant=tenant,
            acting_tenant=acting_tenant,
        )
        # Include legacy policy content in the history/cache stamp as well. Old rows
        # can change independently of V2 (for example during an offline import).
        scopes = ctx.scopes or {}
        ids = list(scopes)
        for r in await self._repo.get_applicable_rls_policies(
            tenant_id=acting_tenant.id,
            dataset_ids=ids,
            user_id=user.id,
            role_ids=role_ids,
        ):
            scope = scopes[r.dataset_id]
            pred = r.predicate_json or {}
            scope.setdefault("legacy_rows", {})[str(r.id)] = pred
            key = pred.get("attr_key")
            if (
                key
                and ctx.attributes_json.get(key) in (None, "", [])
                and not _bypass_matches(ctx, list(pred.get("bypass_roles") or []))
            ):
                scope["missing"] = str(key)
        for c in await self._repo.get_applicable_cls_policies(
            tenant_id=acting_tenant.id,
            dataset_ids=ids,
            user_id=user.id,
            role_ids=role_ids,
        ):
            scopes[c.dataset_id].setdefault("legacy_cols", {})[str(c.id)] = [
                c.column_name,
                c.action,
                c.mask_config_json,
            ]
        return ctx

    async def get_profile(
        self,
        user_id: uuid.UUID,
        *,
        effective_tenant_id: uuid.UUID | None = None,
    ) -> UserProfile:
        user = await self._repo.get_user_by_id(user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("User is inactive or missing", code="ACCOUNT_DISABLED")
        tenant = await self._require_active_tenant(user.tenant_id)
        roles = await self._repo.get_user_roles(user.id)
        return await self._build_profile(
            user,
            tenant,
            roles,
            effective_tenant_id=effective_tenant_id,
        )

    async def change_password(
        self,
        *,
        user_id: uuid.UUID,
        current_password: str,
        new_password: str,
    ) -> AuthSessionResult:
        user = await self._repo.get_user_by_id(user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("User is inactive or missing", code="ACCOUNT_DISABLED")
        tenant = await self._require_active_tenant(user.tenant_id)

        if not verify_password(current_password, user.password_hash):
            logger.warning(
                "Failed self password change: wrong current password",
                extra={"user_id": str(user.id)},
            )
            raise UnauthorizedError(
                "Current password is incorrect",
                code="INVALID_CURRENT_PASSWORD",
            )

        if new_password == current_password:
            raise BadRequestError(
                "New password must be different from current password",
                code="PASSWORD_UNCHANGED",
            )

        user.password_hash = hash_password(new_password)
        revoked_count = await self._repo.revoke_all_user_refresh_tokens(user.id)
        roles = await self._repo.get_user_roles(user.id)
        new_session = await self._issue_session(user, tenant, roles)
        await self._repo.commit()

        logger.info(
            "User changed password and revoked prior sessions",
            extra={"user_id": str(user.id), "sessions_revoked": revoked_count},
        )
        return new_session

    async def get_my_permissions(
        self,
        user_id: uuid.UUID,
        *,
        effective_tenant_id: uuid.UUID | None = None,
    ) -> MyPermissionsResponse:
        user = await self._repo.get_user_by_id(user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("User is inactive or missing", code="ACCOUNT_DISABLED")
        home_tenant = await self._require_active_tenant(user.tenant_id)
        requested = (
            effective_tenant_id
            if effective_tenant_id is not None and effective_tenant_id != home_tenant.id
            else None
        )
        ctx = await self.security_context(user.id, requested_tenant_id=requested)
        scope_tenant_id = ctx.effective_tenant_id
        scope_tenant = home_tenant
        if scope_tenant_id != home_tenant.id:
            target = await self._repo.get_tenant_by_id(scope_tenant_id)
            if target is not None:
                scope_tenant = target

        roles = list(ctx.roles)
        role_ids = await self._repo.get_user_role_ids(user.id)
        role_set = {r.lower() for r in roles}
        is_super = "super_admin" in role_set
        is_admin = "admin" in role_set or is_super
        attrs = dict(user.attributes_json or {})

        dom_access_pairs = (
            [
                (d, "admin" if is_super else "read")
                for d in await self._repo.session.scalars(
                    select(Domain)
                    .where(
                        Domain.tenant_id == scope_tenant.id,
                        Domain.id.in_(ctx.allowed_domain_ids),
                    )
                    .order_by(Domain.code)
                )
            ]
            if ctx.allowed_domain_ids
            else []
        )
        domain_ids = [d.id for d, _ in dom_access_pairs]
        datasets = await self._repo.get_active_datasets_for_domains(
            domain_ids,
            tenant_id=scope_tenant.id,
        )
        dataset_ids = [ds.id for ds in datasets]

        rls_policies = await self._repo.get_applicable_rls_policies(
            tenant_id=scope_tenant.id,
            dataset_ids=dataset_ids,
            user_id=user.id,
            role_ids=role_ids,
        )
        cls_policies = await self._repo.get_applicable_cls_policies(
            tenant_id=scope_tenant.id,
            dataset_ids=dataset_ids,
            user_id=user.id,
            role_ids=role_ids,
        )

        rls_by_ds: dict[uuid.UUID, list[RLSPolicy]] = {}
        for rp in rls_policies:
            rls_by_ds.setdefault(rp.dataset_id, []).append(rp)

        cls_by_ds: dict[uuid.UUID, list[CLSPolicy]] = {}
        for cp in cls_policies:
            cls_by_ds.setdefault(cp.dataset_id, []).append(cp)

        datasets_by_domain: dict[uuid.UUID, list[MyDatasetPermissionSummary]] = {}
        missing_attr_domains: list[str] = []

        for ds in datasets:
            if not ctx.dataset_allowed(ds.id, ds.domain_id):
                continue
            scope = (ctx.scopes or {}).get(ds.id, {})
            extra_rls, extra_cls = rules_for(scope)
            ds_rls = rls_by_ds.get(ds.id, [])
            summaries: list[str] = []
            has_missing_attr = False
            any_applied = False
            any_bypassed = False

            for rp in ds_rls:
                pred = dict(rp.predicate_json or {})
                bypass_roles = list(pred.get("bypass_roles") or [])
                if bypass_roles and _bypass_matches(ctx, bypass_roles):
                    any_bypassed = True
                    continue

                attr_key = str(pred.get("attr_key") or "").strip()
                if attr_key:
                    raw_val = attrs.get(attr_key)
                    if raw_val in (None, [], ""):
                        has_missing_attr = True
                        summaries.append(
                            f"受限保护：该数据集启用了行级权限，但当前账号缺少属性「{attr_key}」，查询将被保护拦截（不返回明细）"
                        )
                    else:
                        any_applied = True
                        summaries.append(
                            f"按本人属性「{attr_key}」限定数据范围（当前值：{_format_attr_value(raw_val)}）"
                        )
                else:
                    any_applied = True
                    summaries.append("按预设业务范围受控过滤")

            if extra_rls:
                any_applied = True
            for g in scope.get("grants", []):
                summaries.append(g["role"] + " · " + ("按条件授权" if g["groups"] else "全部记录"))
            for ban in scope.get("bans", []):
                summaries.append(ban["role"] + " · 显式禁止优先")
            if has_missing_attr:
                row_scope_status: Literal["unrestricted", "filtered", "restricted_missing_attr"] = (
                    "restricted_missing_attr"
                )
            elif any_applied:
                row_scope_status = "filtered"
            else:
                row_scope_status = "unrestricted"
                if any_bypassed:
                    summaries.append("当前角色可查看本数据集授权范围内的全量行数据")
                else:
                    summaries.append("未配置额外行级限制，按主题域授权范围访问")

            legacy_cols = cls_by_ds.get(ds.id, [])
            protections: list[CLSPolicy | CLSRule] = [
                *merge_protections(
                    extra_cls,
                    {c.column_name.casefold() for c in legacy_cols if c.action != "allow"},
                ),
                *legacy_cols,
            ]
            eff_cls: dict[str, str] = {}
            for protection in protections:
                action = str(protection.action)
                if action not in _CLS_SEVERITY:
                    action = "mask_partial"
                col_key = protection.column_name.strip()
                prev = eff_cls.get(col_key.lower())
                if prev is None or _CLS_SEVERITY[action] >= _CLS_SEVERITY[prev]:
                    eff_cls[col_key.lower()] = action

            col_casing: dict[str, str] = {}
            for protection in protections:
                col_casing.setdefault(
                    protection.column_name.strip().lower(), protection.column_name.strip()
                )

            masked_columns: list[MyColumnProtectionItem] = []
            for lower_col, eff_action in eff_cls.items():
                if eff_action in ("mask_partial", "mask_hash", "deny"):
                    typed_action: Literal["mask_partial", "mask_hash", "deny"] = eff_action  # type: ignore[assignment]
                    masked_columns.append(
                        MyColumnProtectionItem(
                            column_name=col_casing[lower_col],
                            action=typed_action,
                            label=_CLS_LABELS[eff_action],
                        )
                    )

            datasets_by_domain.setdefault(ds.domain_id, []).append(
                MyDatasetPermissionSummary(
                    dataset_code=ds.code,
                    dataset_name=ds.name,
                    row_scope_status=row_scope_status,
                    row_scope_summaries=summaries,
                    has_missing_rls_attr=has_missing_attr,
                    masked_columns=masked_columns,
                )
            )
            if has_missing_attr:
                missing_attr_domains.append(ds.name)

        domain_items: list[MyDomainAccessItem] = []
        for dom, access_level in dom_access_pairs:
            typed_access: Literal["admin", "manage", "read"] = (
                "admin"
                if access_level == "admin"
                else "manage"
                if access_level == "manage"
                else "read"
            )
            domain_items.append(
                MyDomainAccessItem(
                    id=dom.id,
                    code=dom.code,
                    name=dom.name,
                    access=typed_access,
                    datasets=datasets_by_domain.get(dom.id, []),
                )
            )

        summary_warnings: list[str] = sorted(set(ctx.rejected.values()))
        if not domain_items:
            summary_warnings.append("当前账号暂未获得任何主题域访问授权，请联系管理员配置。")
        if missing_attr_domains:
            summary_warnings.append(
                f"部分数据集（{'、'.join(dict.fromkeys(missing_attr_domains))}）因缺少对应行级属性处于受限保护状态，请联系管理员补齐属性。"
            )

        return MyPermissionsResponse(
            user_id=user.id,
            tenant_id=scope_tenant.id,
            tenant_code=scope_tenant.code,
            tenant_name=scope_tenant.name,
            username=user.username,
            display_name=user.display_name,
            email=user.email,
            roles=roles,
            is_admin=is_admin,
            is_super_admin=is_super,
            attributes_json=attrs,
            capabilities=ctx.capabilities or [],
            organizations=ctx.organizations,
            properties=ctx.properties,
            access_revision=ctx.revision,
            domains=domain_items,
            summary_warnings=summary_warnings,
        )
