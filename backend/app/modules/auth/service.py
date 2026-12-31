"""Domain authentication service (strictly decoupled from FastAPI HTTP objects)."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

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
from app.db.models.auth import RefreshToken, User
from app.db.models.tenant import Tenant
from app.modules.access.engine import build_context, merged_capabilities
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
from app.modules.query_guard.contracts import UserSecurityContext

logger = logging.getLogger("app.auth")

_CLS_LABELS: dict[str, str] = {
    "mask_partial": "部分掩码脱敏",
    "deny": "禁访拦截",
}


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
    """Derive default capability codes from built-in role names."""
    _, _, caps = merged_capabilities(Config(), list(roles))
    return caps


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
        ctx: UserSecurityContext,
        *,
        acting_tenant: Tenant | None = None,
        allowed_domain_codes: list[str] | None = None,
    ) -> UserProfile:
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
            tenant_count=ctx.tenant_count,
            multi_tenant_enabled=ctx.multi_tenant_enabled,
            is_super_admin=ctx.is_super_admin,
            email=user.email,
            username=user.username,
            display_name=user.display_name,
            is_active=user.is_active,
            roles=list(ctx.roles),
            tier=ctx.tier,
            can_export=ctx.can_export,
            data_groups=list(ctx.data_groups),
            data_group_names=list(ctx.data_group_names),
            allowed_domain_ids=list(ctx.allowed_domain_ids),
            allowed_domain_codes=list(allowed_domain_codes or []),
            capabilities=list(ctx.capabilities or []),
            access_revision=ctx.revision,
            properties=dict(ctx.properties),
            last_login_at=user.last_login_at,
        )

    async def _build_profile(
        self,
        user: User,
        tenant: Tenant,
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
            allowed_domain_ids=ctx.allowed_domain_ids,
        )
        return self._to_profile(
            user,
            tenant,
            ctx,
            acting_tenant=acting_tenant,
            allowed_domain_codes=codes,
        )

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
        profile = await self._build_profile(user, tenant)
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
        roles = await self._repo.get_user_roles(user.id, tenant_id=tenant.id)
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
        # Lock the user row to serialize concurrent refresh / password-change / revocation.
        user = await self._repo.lock_user(stored.user_id)
        if user is None or not user.is_active:
            await self._repo.revoke_refresh_token(stored)
            await self._repo.commit()
            raise UnauthorizedError("User is inactive or missing", code="ACCOUNT_DISABLED")

        # Re-read token state under the user lock.
        stored = await self._repo.get_refresh_token_by_hash(token_hash) or stored
        if stored.revoked_at is not None:
            logger.warning(
                "Revoked refresh token reused; revoking all sessions",
                extra={"user_id": str(stored.user_id)},
            )
            await self._repo.revoke_all_user_refresh_tokens(stored.user_id)
            await self._repo.commit()
            raise UnauthorizedError("Refresh token has been revoked", code="REFRESH_TOKEN_REUSED")

        if stored.tenant_id != user.tenant_id:
            await self._repo.revoke_all_user_refresh_tokens(user.id)
            await self._repo.commit()
            raise UnauthorizedError("Refresh token tenant mismatch", code="INVALID_REFRESH_TOKEN")

        if _ensure_utc(stored.expires_at) <= now:
            await self._repo.revoke_refresh_token(stored)
            await self._repo.commit()
            raise UnauthorizedError("Refresh token has expired", code="REFRESH_TOKEN_EXPIRED")

        tenant = await self._repo.get_tenant_by_id(user.tenant_id)
        if tenant is None or tenant.status != "active":
            await self._repo.revoke_refresh_token(stored)
            await self._repo.commit()
            raise ForbiddenError("Tenant is suspended or inactive", code="TENANT_SUSPENDED")

        new_raw_refresh = generate_refresh_token()
        new_refresh_hash = hash_refresh_token(new_raw_refresh)
        consumed = await self._repo.consume_refresh_token_atomic(
            token_id=stored.id,
            user_id=user.id,
            tenant_id=user.tenant_id,
            replaced_by_hash=new_refresh_hash,
            now=now,
        )
        if not consumed:
            await self._repo.revoke_all_user_refresh_tokens(user.id)
            await self._repo.commit()
            raise UnauthorizedError("Refresh token has been revoked", code="REFRESH_TOKEN_REUSED")

        roles = await self._repo.get_user_roles(user.id, tenant_id=tenant.id)
        refresh_expires_at = now + timedelta(days=self._settings.refresh_token_expire_days)
        refresh_record = await self._repo.save_refresh_token(
            tenant_id=tenant.id,
            user_id=user.id,
            token_hash=new_refresh_hash,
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
        profile = await self._build_profile(user, tenant)
        await self._repo.commit()
        return AuthSessionResult(
            response=TokenResponse(
                access_token=access_token,
                expires_in=expires_in,
                user=profile,
            ),
            refresh_token=new_raw_refresh,
        )

    async def logout(
        self,
        *,
        raw_refresh_token: str | None,
        sid: uuid.UUID | None = None,
    ) -> None:
        token_hash = hash_refresh_token(raw_refresh_token) if raw_refresh_token else None
        stored = await self._repo.get_refresh_token_by_hash(token_hash) if token_hash else None
        target_user_id: uuid.UUID | None = stored.user_id if stored is not None else None
        if target_user_id is None and sid is not None:
            sid_tok = (
                await self._repo.session.execute(
                    select(RefreshToken.user_id).where(RefreshToken.id == sid)
                )
            ).scalar_one_or_none()
            target_user_id = sid_tok
        if target_user_id is None:
            return
        # Serialize logout revocation with concurrent /auth/refresh via user row lock,
        # and revoke the ENTIRE rotation chain (covering both old token & newly rotated tokens).
        await self._repo.lock_user(target_user_id)
        revoked = await self._repo.revoke_refresh_token_chain(
            user_id=target_user_id,
            seed_token_id=sid,
            seed_token_hash=token_hash,
        )
        if revoked or (stored is not None and stored.revoked_at is None):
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
        roles, is_super = await self._repo.get_role_snapshot(user.id, tenant_id=tenant.id)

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

        tenant_count = await self._repo.count_effective_tenants()
        return await build_context(
            self._repo.session,
            user,
            roles,
            home_tenant=tenant,
            acting_tenant=acting_tenant,
            tenant_count=tenant_count,
        )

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
        return await self._build_profile(
            user,
            tenant,
            effective_tenant_id=effective_tenant_id,
        )

    async def change_password(
        self,
        *,
        user_id: uuid.UUID,
        current_password: str,
        new_password: str,
    ) -> AuthSessionResult:
        user = await self._repo.lock_user(user_id)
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
        roles = await self._repo.get_user_roles(user.id, tenant_id=tenant.id)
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

        domains = await self._repo.get_domains_by_ids(
            tenant_id=scope_tenant.id,
            domain_ids=ctx.allowed_domain_ids,
        )
        datasets = await self._repo.get_active_datasets_for_domains(
            [d.id for d in domains],
            tenant_id=scope_tenant.id,
        )

        datasets_by_domain: dict[uuid.UUID, list[MyDatasetPermissionSummary]] = {}
        missing_attr_datasets: list[str] = []

        for ds in datasets:
            if not ctx.dataset_allowed(ds.id, ds.domain_id):
                continue
            scope = (ctx.scopes or {}).get(ds.id, {})
            row_mode = scope.get("row_mode", "empty")
            missing_attrs: list[str] = list(scope.get("missing_attrs") or [])
            summaries: list[str] = []

            for g in scope.get("grants", []):
                g_label = g.get("group_name") or g["role"]
                if g["mode"] == "all_rows":
                    note = (
                        "（该表不含过滤字段，默认放行）"
                        if g.get("absent_columns_allowed")
                        else ""
                    )
                    summaries.append(f"{g_label} · 全部行{note}")
                elif g["mode"] == "by_attributes":
                    desc = " 且 ".join(
                        f"{t['column']} ∈ {'、'.join(t['values'])}" for t in g["terms"]
                    )
                    summaries.append(f"{g_label} · {desc}")
                else:
                    miss = "、".join(g.get("missing_attrs") or [])
                    if miss:
                        summaries.append(f"{g_label} · 缺少标签「{miss}」（受控返回 0 行）")
                    else:
                        summaries.append(f"{g_label} · 受控空范围（0 行）")

            if row_mode == "all_rows":
                row_scope_status: Literal["unrestricted", "filtered", "restricted_missing_attr"] = (
                    "unrestricted"
                )
            elif row_mode == "filtered":
                row_scope_status = "filtered"
            else:
                row_scope_status = "restricted_missing_attr"
                missing_attr_datasets.append(ds.name)

            masked_columns: list[MyColumnProtectionItem] = []
            for col_name, level in (scope.get("columns") or {}).items():
                if level in ("mask_partial", "deny"):
                    typed_action: Literal["mask_partial", "deny"] = (
                        "mask_partial" if level == "mask_partial" else "deny"
                    )
                    masked_columns.append(
                        MyColumnProtectionItem(
                            column_name=col_name,
                            action=typed_action,
                            label=_CLS_LABELS[level],
                        )
                    )

            datasets_by_domain.setdefault(ds.domain_id, []).append(
                MyDatasetPermissionSummary(
                    dataset_code=ds.code,
                    dataset_name=ds.name,
                    row_scope_status=row_scope_status,
                    row_scope_summaries=summaries,
                    has_missing_rls_attr=bool(missing_attrs and row_mode == "empty"),
                    masked_columns=masked_columns,
                    unclassified_columns=list(scope.get("unclassified_columns") or []),
                )
            )

        is_admin = ctx.tier == "admin"
        access_level: Literal["admin", "manage", "read"] = (
            "admin" if is_admin else "manage" if ctx.permits("semantic:manage") else "read"
        )
        domain_items = [
            MyDomainAccessItem(
                id=dom.id,
                code=dom.code,
                name=dom.name,
                access=access_level,
                datasets=datasets_by_domain.get(dom.id, []),
            )
            for dom in domains
        ]

        summary_warnings: list[str] = sorted(set(ctx.rejected.values()))
        if not domain_items and not ctx.is_super_admin:
            summary_warnings.append("当前账号暂未获得任何数据集访问授权，请联系管理员配置。")
        if missing_attr_datasets:
            joined = "、".join(dict.fromkeys(missing_attr_datasets))
            summary_warnings.append(
                f"部分数据集（{joined}）因缺少必要行级属性返回 0 行，请联系管理员补齐属性。"
            )

        return MyPermissionsResponse(
            user_id=user.id,
            tenant_id=scope_tenant.id,
            tenant_code=scope_tenant.code,
            tenant_name=scope_tenant.name,
            tenant_count=ctx.tenant_count,
            multi_tenant_enabled=ctx.multi_tenant_enabled,
            username=user.username,
            display_name=user.display_name,
            email=user.email,
            roles=list(ctx.roles),
            tier=ctx.tier,
            can_export=ctx.can_export,
            data_groups=list(ctx.data_groups),
            data_group_names=list(ctx.data_group_names),
            is_admin=is_admin,
            is_super_admin=ctx.is_super_admin,
            capabilities=list(ctx.capabilities or []),
            access_revision=ctx.revision,
            properties=dict(ctx.properties),
            domains=domain_items,
            summary_warnings=summary_warnings,
        )
