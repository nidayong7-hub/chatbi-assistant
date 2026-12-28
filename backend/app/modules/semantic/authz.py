"""Domain-level RBAC/ABAC authorization helpers for the semantic layer."""

from __future__ import annotations

import uuid

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ForbiddenError
from app.db.models.auth import Role
from app.db.models.governance import DomainPermission
from app.modules.query_guard.contracts import UserSecurityContext


def assert_domain_read(ctx: UserSecurityContext, domain_id: uuid.UUID) -> None:
    """Allow admins or callers granted active permission on the target domain."""
    if ctx.has_role("admin"):
        return
    if domain_id not in ctx.allowed_domain_ids:
        raise ForbiddenError(
            "You do not have read access to this semantic domain",
            code="DOMAIN_FORBIDDEN",
        )


def allowed_domain_filter(ctx: UserSecurityContext) -> set[uuid.UUID] | None:
    """Return None for admins (unrestricted), or the caller's allowed domain ID set."""
    if ctx.has_role("admin"):
        return None
    return set(ctx.allowed_domain_ids)


async def has_domain_manage_permission(
    session: AsyncSession,
    ctx: UserSecurityContext,
    domain_id: uuid.UUID,
) -> bool:
    """Check whether caller is admin or holds an explicit DomainPermission(permission='manage')."""
    if ctx.has_role("admin"):
        return True
    if not ctx.has_any_role(("analyst", "data_steward")):
        return False

    return await has_explicit_manage(session, ctx, domain_id)


async def has_explicit_manage(
    session: AsyncSession, ctx: UserSecurityContext, domain_id: uuid.UUID
) -> bool:
    role_ids: list[uuid.UUID] = []
    if ctx.roles:
        res = await session.execute(select(Role.id).where(Role.name.in_(ctx.roles)))
        role_ids = list(res.scalars().all())

    subject_clauses = [
        and_(
            DomainPermission.subject_type == "user",
            DomainPermission.subject_id == ctx.user_id,
        )
    ]
    if role_ids:
        subject_clauses.append(
            and_(
                DomainPermission.subject_type == "role",
                DomainPermission.subject_id.in_(role_ids),
            )
        )

    stmt = select(DomainPermission.id).where(
        DomainPermission.domain_id == domain_id,
        DomainPermission.permission == "manage",
        DomainPermission.is_active.is_(True),
        or_(*subject_clauses),
    )
    return (await session.execute(stmt)).first() is not None


async def assert_domain_manage(
    session: AsyncSession,
    ctx: UserSecurityContext,
    domain_id: uuid.UUID,
) -> None:
    """Raise 403 unless caller is admin or holds manage permission on domain_id."""
    if not await has_domain_manage_permission(session, ctx, domain_id):
        raise ForbiddenError(
            "You do not have manage permission for this semantic domain",
            code="DOMAIN_MANAGE_FORBIDDEN",
        )


def assert_admin(ctx: UserSecurityContext, action: str = "perform this action") -> None:
    """Raise 403 unless caller holds the admin role."""
    if not ctx.has_role("admin"):
        raise ForbiddenError(
            f"Admin role is required to {action}",
            code="INSUFFICIENT_ROLE",
        )
