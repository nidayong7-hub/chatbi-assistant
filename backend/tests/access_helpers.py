"""Shared helpers for setting simplified AccessState policies in tests."""

from __future__ import annotations

from uuid import UUID

from app.db.models import AccessState, Dataset, Role, UserRole
from app.modules.access.engine import fields
from app.modules.access.models import (
    Attribute,
    AttributeFilter,
    Config,
    Level,
    Membership,
    Policy,
    RoleDef,
    RowMode,
    Tier,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def ensure_tenant_role(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    name: str,
    tier: Tier = "viewer",
    can_export: bool = False,
    is_system: bool = False,
) -> Role:
    role = await db.scalar(select(Role).where(Role.tenant_id == tenant_id, Role.name == name))
    if role is None:
        role = Role(
            tenant_id=tenant_id,
            name=name,
            description=name,
            scope="tenant",
            is_system=is_system,
        )
        db.add(role)
        await db.flush()
    if not is_system:
        state = await db.get(AccessState, tenant_id)
        if state is None:
            state = AccessState(tenant_id=tenant_id, revision=0, config={})
            db.add(state)
            await db.flush()
        cfg = Config.model_validate(state.config or {})
        cfg.role_defs[name] = RoleDef(tier=tier, can_export=can_export)
        state.config = cfg.model_dump(mode="json")
        state.revision += 1
        await db.flush()
    return role


async def assign_role(db: AsyncSession, user_id: UUID, role_id: UUID) -> None:
    existing = await db.scalar(
        select(UserRole).where(UserRole.user_id == user_id, UserRole.role_id == role_id)
    )
    if existing is None:
        db.add(UserRole(user_id=user_id, role_id=role_id))
        await db.flush()


async def grant_dataset_policy(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    role_name: str,
    dataset: Dataset,
    mode: RowMode = "all_rows",
    filters: list[tuple[str, str]] | None = None,
    column_overrides: dict[str, Level] | None = None,
    default_level: Level = "allow",
    attributes: dict[str, list[str]] | None = None,
    member_values: dict[UUID, dict[str, list[str]]] | None = None,
    role_def: RoleDef | None = None,
) -> None:
    """Create or replace a simplified role-dataset policy in AccessState."""
    state = await db.get(AccessState, tenant_id)
    if state is None:
        state = AccessState(tenant_id=tenant_id, revision=0, config={})
        db.add(state)
        await db.flush()
    cfg = Config.model_validate(state.config or {})
    if role_def is not None:
        cfg.role_defs[role_name] = role_def
    if attributes:
        for attr_name, opts in attributes.items():
            cfg.attributes[attr_name] = Attribute(name=attr_name, options=list(opts))
    if member_values:
        for uid, vals in member_values.items():
            existing = cfg.members.get(str(uid)) or Membership()
            merged = dict(existing.values)
            merged.update(vals)
            cfg.members[str(uid)] = Membership(values=merged)
    cols: dict[str, Level] = {c: default_level for c in fields(dataset)}
    if column_overrides:
        cols.update(column_overrides)
    flt_objs = [AttributeFilter(column=c, attribute=a) for c, a in (filters or [])]
    cfg.policies = [
        p for p in cfg.policies if (p.role, p.dataset) != (role_name, dataset.id)
    ]
    cfg.policies.append(
        Policy(
            role=role_name,
            dataset=dataset.id,
            mode=mode,
            filters=flt_objs,
            columns=cols,
        )
    )
    state.config = cfg.model_dump(mode="json")
    state.revision += 1
    await db.flush()
