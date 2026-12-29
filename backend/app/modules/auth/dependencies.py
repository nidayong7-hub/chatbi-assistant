"""FastAPI dependencies for Bearer auth, UserSecurityContext, and RBAC checks."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import BadRequestError, ForbiddenError, UnauthorizedError
from app.core.logging import set_tenant_id
from app.db.session import get_db_session
from app.modules.auth.repository import AuthRepository
from app.modules.auth.service import AuthService
from app.modules.query_guard.contracts import UserSecurityContext

_bearer_scheme = HTTPBearer(auto_error=False)
_FORBIDDEN_QUERY_TOKEN_PARAMS = ("token", "access_token", "auth_token", "jwt")
TENANT_HEADER = "X-Tenant-Id"


def get_auth_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> AuthService:
    """Assemble AuthService from request-scoped DB session and settings."""
    return AuthService(AuthRepository(session), settings)


async def get_current_user_context(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    service: AuthService = Depends(get_auth_service),
) -> UserSecurityContext:
    """Authenticate caller strictly via Authorization Bearer header (no URL query tokens)."""
    for param in _FORBIDDEN_QUERY_TOKEN_PARAMS:
        if param in request.query_params:
            raise UnauthorizedError(
                "Passing authentication tokens via URL query parameters is forbidden",
                code="QUERY_TOKEN_FORBIDDEN",
            )

    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise UnauthorizedError(
            "Missing or invalid Authorization Bearer header",
            code="MISSING_TOKEN",
            headers={"WWW-Authenticate": "Bearer"},
        )

    raw_tenant_hdr = request.headers.get(TENANT_HEADER, "").strip()
    requested_tenant_id: uuid.UUID | None = None
    if raw_tenant_hdr:
        try:
            requested_tenant_id = uuid.UUID(raw_tenant_hdr)
        except ValueError as exc:
            raise BadRequestError(
                "Invalid X-Tenant-Id header (must be a valid UUID)",
                code="INVALID_TENANT_HEADER",
            ) from exc

    ctx = await service.authenticate_access_token(
        credentials.credentials,
        requested_tenant_id=requested_tenant_id,
    )
    set_tenant_id(str(ctx.effective_tenant_id))
    request.state.tenant_id = str(ctx.effective_tenant_id)
    return ctx


async def require_super_admin(
    ctx: UserSecurityContext = Depends(get_current_user_context),
) -> UserSecurityContext:
    """Enforce that the caller holds the platform-level super_admin role."""
    if not ctx.is_super_admin:
        raise ForbiddenError(
            "Platform super_admin role is required for this resource",
            code="SUPER_ADMIN_REQUIRED",
        )
    return ctx


async def require_tenant_admin(
    ctx: UserSecurityContext = Depends(get_current_user_context),
) -> UserSecurityContext:
    """Enforce that the caller is either tenant admin or platform super_admin."""
    if not ctx.is_any_admin:
        raise ForbiddenError(
            "Tenant administrator permissions are required for this resource",
            code="INSUFFICIENT_ROLE",
        )
    return ctx


def require_roles(
    *allowed_roles: str,
) -> Callable[[UserSecurityContext], Coroutine[Any, Any, UserSecurityContext]]:
    """Create a FastAPI dependency enforcing that caller holds at least one required role."""
    if not allowed_roles:
        raise ValueError("require_roles() expects at least one role name")

    async def _check_roles(
        ctx: UserSecurityContext = Depends(get_current_user_context),
    ) -> UserSecurityContext:
        if not ctx.has_any_role(allowed_roles):
            raise ForbiddenError(
                "Insufficient role permissions for this resource",
                code="INSUFFICIENT_ROLE",
            )
        return ctx

    return _check_roles


def require_operation(
    op: str,
) -> Callable[[UserSecurityContext], Coroutine[Any, Any, UserSecurityContext]]:
    async def check(
        ctx: UserSecurityContext = Depends(get_current_user_context),
    ) -> UserSecurityContext:
        ctx.require(op)
        return ctx

    return check
