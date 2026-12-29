"""Domain-level authorization helpers for the semantic layer (single permission source)."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ForbiddenError
from app.modules.query_guard.contracts import UserSecurityContext


def assert_domain_read(ctx: UserSecurityContext, domain_id: uuid.UUID) -> None:
    """Check the effective authorized domains computed by the unified access engine."""
    if domain_id not in ctx.allowed_domain_ids:
        raise ForbiddenError(
            "You do not have read access to this semantic domain",
            code="DOMAIN_FORBIDDEN",
        )


def allowed_domain_filter(ctx: UserSecurityContext) -> set[uuid.UUID] | None:
    """Scope all domain queries to the current user's authorized domains."""
    return set(ctx.allowed_domain_ids)


async def has_domain_manage_permission(
    _session: AsyncSession,
    ctx: UserSecurityContext,
    domain_id: uuid.UUID,
) -> bool:
    """Check whether caller holds semantic:manage and read access to domain_id."""
    if ctx.permits("governance:manage"):
        return True
    return ctx.permits("semantic:manage") and domain_id in ctx.allowed_domain_ids


async def assert_domain_manage(
    session: AsyncSession,
    ctx: UserSecurityContext,
    domain_id: uuid.UUID,
) -> None:
    """Raise 403 unless caller holds semantic:manage on domain_id."""
    if not await has_domain_manage_permission(session, ctx, domain_id):
        raise ForbiddenError(
            "You do not have manage permission for this semantic domain",
            code="DOMAIN_MANAGE_FORBIDDEN",
        )


def assert_admin(ctx: UserSecurityContext, action: str = "perform this action") -> None:
    """Raise 403 unless caller holds governance:manage capability."""
    if not ctx.permits("governance:manage"):
        raise ForbiddenError(
            f"Administrator permissions are required to {action}",
            code="OPERATION_FORBIDDEN",
        )
