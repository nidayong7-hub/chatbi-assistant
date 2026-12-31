"""Shared helpers for setting V3 AccessState data groups in tests."""

from __future__ import annotations

from uuid import UUID

from app.db.models import AccessState, Dataset, Role, User, UserRole
from app.modules.access.engine import fields
from app.modules.access.models import (
    Attribute,
    AttributeFilter,
    Config,
    DataGroup,
    DatasetOverride,
    Level,
    MemberBinding,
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
    """Ensure a built-in role row exists (compatibility helper for existing tests)."""
    target_name = name if name in ("viewer", "analyst", "admin") else tier
    role = await db.scalar(
        select(Role).where(Role.tenant_id == tenant_id, Role.name == target_name)
    )
    if role is None:
        role = Role(
            tenant_id=tenant_id,
            name=target_name,
            description=target_name,
            scope="tenant",
            is_system=True,
        )
        db.add(role)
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
    can_export: bool = False,
) -> None:
    """Create or update a V3 DataGroup granting dataset and attach role_name holders."""
    state = await db.get(AccessState, tenant_id)
    if state is None:
        state = AccessState(tenant_id=tenant_id, revision=0, config={})
        db.add(state)
        await db.flush()
    cfg = Config.model_validate(state.config or {})

    if attributes:
        for attr_name, opts in attributes.items():
            cfg.attributes[attr_name] = Attribute(name=attr_name, options=list(opts))

    group_id = f"test_{role_name}"
    existing_grp = cfg.data_groups.get(group_id)
    if existing_grp is None:
        existing_grp = DataGroup(
            id=group_id,
            name=f"测试组-{role_name}",
            can_export=can_export,
        )

    if dataset.id not in existing_grp.extra_datasets:
        existing_grp.extra_datasets.append(dataset.id)

    ds_cols = fields(dataset)
    cols: dict[str, Level] = {c: default_level for c in ds_cols}
    if column_overrides:
        cols.update(column_overrides)
    flt_objs = [AttributeFilter(column=c, attribute=a) for c, a in (filters or [])]
    existing_grp.overrides[str(dataset.id)] = DatasetOverride(
        row_mode=mode,
        filters=flt_objs if mode == "by_attributes" else [],
        columns=cols,
    )
    cfg.data_groups[group_id] = existing_grp
    cfg.known_columns[str(dataset.id)] = sorted(ds_cols)

    # Flush pending ORM inserts (e.g. newly added UserRole) before querying holders.
    await db.flush()
    holder_ids = list(
        await db.scalars(
            select(User.id)
            .join(UserRole, UserRole.user_id == User.id)
            .join(Role, Role.id == UserRole.role_id)
            .where(
                User.tenant_id == tenant_id,
                Role.tenant_id == tenant_id,
                Role.name == role_name,
            )
        )
    )
    for uid in holder_ids:
        uid_str = str(uid)
        mb = cfg.members.get(uid_str) or MemberBinding()
        groups = list(mb.groups)
        if group_id not in groups:
            groups.append(group_id)
        cfg.members[uid_str] = MemberBinding(groups=groups, values=dict(mb.values))

    if member_values:
        for uid, vals in member_values.items():
            uid_str = str(uid)
            mb = cfg.members.get(uid_str) or MemberBinding()
            groups = list(mb.groups)
            if group_id not in groups:
                groups.append(group_id)
            merged = dict(mb.values)
            merged.update(vals)
            cfg.members[uid_str] = MemberBinding(groups=groups, values=merged)

    state.config = cfg.model_dump(mode="json")
    state.revision += 1
    await db.flush()
