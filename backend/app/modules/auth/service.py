"""Domain authentication service (strictly decoupled from FastAPI HTTP objects)."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.core.config import Settings
from app.core.errors import UnauthorizedError
from app.core.security import (
    create_access_token,
    decode_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    password_needs_rehash,
    verify_password,
)
from app.db.models.auth import User
from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import TokenResponse, UserProfile
from app.modules.query_guard.contracts import UserSecurityContext

logger = logging.getLogger("app.auth")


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
    role_set = {r.lower() for r in roles}
    caps: set[str] = {"chat:ask", "semantic:read", "explorer:read_registered"}
    if "admin" in role_set:
        caps.update(
            {
                "governance:manage",
                "datasources:manage",
                "semantic:manage",
                "explorer:browse_raw",
                "chat:unmodeled_query",
                "trace:view_dev",
            }
        )
    if "analyst" in role_set:
        caps.update({"semantic:edit_authorized"})
        if "viewer" not in role_set:
            caps.add("chat:unmodeled_query")
    if "data_steward" in role_set:
        caps.update({"semantic:edit_authorized"})
    if role_set & {"developer", "engineer", "security_auditor", "auditor"}:
        caps.add("trace:view_dev")
    return sorted(caps)


class AuthService:
    """Handles password login, refresh token rotation, logout, and security context building."""

    def __init__(self, repo: AuthRepository, settings: Settings) -> None:
        self._repo = repo
        self._settings = settings

    @staticmethod
    def _to_profile(
        user: User,
        roles: list[str],
        *,
        allowed_domain_ids: list[uuid.UUID] | None = None,
        allowed_domain_codes: list[str] | None = None,
    ) -> UserProfile:
        return UserProfile(
            id=user.id,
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

    async def _build_profile(self, user: User, roles: list[str]) -> UserProfile:
        is_admin = "admin" in roles
        if is_admin:
            domain_ids = await self._repo.get_all_active_domain_ids()
        else:
            role_ids = await self._repo.get_user_role_ids(user.id)
            domain_ids = await self._repo.get_allowed_domain_ids(user.id, role_ids)
        domain_codes = await self._repo.get_allowed_domain_codes(
            is_admin=is_admin,
            allowed_domain_ids=domain_ids,
        )
        return self._to_profile(
            user,
            roles,
            allowed_domain_ids=domain_ids,
            allowed_domain_codes=domain_codes,
        )

    async def _issue_session(self, user: User, roles: list[str]) -> AuthSessionResult:
        raw_refresh = generate_refresh_token()
        refresh_expires_at = datetime.now(tz=UTC) + timedelta(
            days=self._settings.refresh_token_expire_days
        )
        refresh_record = await self._repo.save_refresh_token(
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
        )
        profile = await self._build_profile(user, roles)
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

        if password_needs_rehash(user.password_hash):
            user.password_hash = hash_password(password)

        await self._repo.update_last_login(user, datetime.now(tz=UTC))
        roles = await self._repo.get_user_roles(user.id)
        session_result = await self._issue_session(user, roles)
        await self._repo.commit()

        logger.info("User logged in", extra={"user_id": str(user.id), "roles": roles})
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

        roles = await self._repo.get_user_roles(user.id)
        new_session = await self._issue_session(user, roles)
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

    async def authenticate_access_token(self, access_token: str) -> UserSecurityContext:
        claims = decode_access_token(
            access_token,
            secret_key=self._settings.jwt_secret_key,
            algorithm=self._settings.jwt_algorithm,
        )
        return await self.security_context(claims.user_id)

    async def security_context(self, user_id: uuid.UUID) -> UserSecurityContext:
        user = await self._repo.get_user_by_id(user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("User is inactive or missing", code="ACCOUNT_DISABLED")
        if claims.sid is not None:
            session_active = await self._repo.is_refresh_token_active(claims.sid, user.id)
            if not session_active:
                raise UnauthorizedError(
                    "Session has been revoked; please sign in again",
                    code="SESSION_REVOKED",
                )
        roles = await self._repo.get_user_roles(user.id)
        role_ids = await self._repo.get_user_role_ids(user.id)
        allowed_domains = await self._repo.get_allowed_domain_ids(user.id, role_ids)
        return UserSecurityContext(
            user_id=user.id,
            username=user.username,
            email=user.email,
            roles=roles,
            attributes_json=dict(user.attributes_json or {}),
            allowed_domain_ids=allowed_domains,
        )

    async def get_profile(self, user_id: uuid.UUID) -> UserProfile:
        user = await self._repo.get_user_by_id(user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("User is inactive or missing", code="ACCOUNT_DISABLED")
        roles = await self._repo.get_user_roles(user.id)
        return await self._build_profile(user, roles)
