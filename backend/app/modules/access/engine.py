"""Compile one authenticated principal's tenant-scoped permissions and data scopes.

Multi-role merge semantics:
- Functional tier: highest tier (admin > analyst > viewer)
- Export toggle: OR across roles (admin always permits results:export)
- Visible datasets: union across roles (admin tier defaults to all active tenant datasets)
- Row rules (same dataset): OR across roles; missing/empty attr yields 0 rows for THAT role
  (fail-closed); if all granting roles fail on missing attr -> empty scope (1 = 0).
- Column rules (same dataset): strictest wins (deny > mask_partial > allow); unclassified
  or newly added columns default to deny for ALL tiers (including admin) without invalidating
  existing column rules.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import utc_now
from app.db.models import (
    AccessChange,
    AccessState,
    Dataset,
    DataSource,
    Domain,
    RefreshToken,
    Role,
    Tenant,
    User,
    UserRole,
)
from app.modules.access.models import Config, Membership, RoleDef, Tier
from app.modules.query_guard.contracts import CLSRule, RLSPredicateRule, UserSecurityContext

TIER_ORDER: dict[Tier, int] = {"viewer": 0, "analyst": 1, "admin": 2}
CLS_SEVERITY: dict[str, int] = {"allow": 0, "mask_partial": 1, "deny": 2}

VIEWER_OPS: tuple[str, ...] = (
    "chat:ask",
    "dashboard:read",
    "explorer:read_registered",
    "files:upload",
    "trace:read",
)
ANALYST_OPS: tuple[str, ...] = (
    *VIEWER_OPS,
    "semantic:read",
    "semantic:manage",
    "trace:view_dev",
)
ADMIN_OPS: tuple[str, ...] = (
    *ANALYST_OPS,
    "results:export",
    "governance:manage",
    "datasources:manage",
    "explorer:browse_raw",
    "chat:unmodeled_query",
)
SUPER_ADMIN_OPS: tuple[str, ...] = ("platform:manage_tenants",)

BUILTIN_ROLE_DEFS: dict[str, RoleDef] = {
    "viewer": RoleDef(tier="viewer", can_export=False),
    "analyst": RoleDef(tier="analyst", can_export=False),
    "admin": RoleDef(tier="admin", can_export=True),
}

TIER_OPS: dict[Tier, tuple[str, ...]] = {
    "viewer": VIEWER_OPS,
    "analyst": ANALYST_OPS,
    "admin": ADMIN_OPS,
}

DATA_OPS = {"chat:ask", "explorer:read_registered", "dashboard:read", "semantic:read"}


def role_def(cfg: Config, role: str) -> RoleDef | None:
    """Resolve functional tier and export flag for a tenant role (None for unknown/platform)."""
    if role == "super_admin":
        return None
    if role in BUILTIN_ROLE_DEFS:
        return BUILTIN_ROLE_DEFS[role]
    return cfg.role_defs.get(role)


def operations(cfg: Config, role: str) -> list[str]:
    """Return operation strings granted by a single role."""
    if role == "super_admin":
        return list(SUPER_ADMIN_OPS)
    rdef = role_def(cfg, role)
    if rdef is None:
        return []
    ops = list(TIER_OPS[rdef.tier])
    if rdef.can_export and "results:export" not in ops:
        ops.append("results:export")
    return ops


def merged_capabilities(
    cfg: Config,
    roles: list[str],
    *,
    is_delegated_super_admin: bool = False,
) -> tuple[Tier | None, bool, list[str]]:
    """Merge tier (highest), can_export (OR), and operation list across all roles.

    When a platform super_admin acts in a delegated tenant via X-Tenant-Id, ALL home-tenant
    business roles are ignored: only platform:manage_tenants + governance:manage are granted.
    """
    is_super = "super_admin" in roles
    if is_super and is_delegated_super_admin:
        return None, False, sorted({*SUPER_ADMIN_OPS, "governance:manage"})

    tenant_tiers: list[RoleDef] = []
    for r in roles:
        rdef = role_def(cfg, r)
        if rdef is not None:
            tenant_tiers.append(rdef)

    if not tenant_tiers:
        if is_super:
            return None, False, list(SUPER_ADMIN_OPS)
        return None, False, []

    best_tier: Tier = max((rd.tier for rd in tenant_tiers), key=lambda t: TIER_ORDER[t])
    can_export = (best_tier == "admin") or any(rd.can_export for rd in tenant_tiers)
    ops = set(TIER_OPS[best_tier])
    if can_export:
        ops.add("results:export")
    if is_super:
        ops.update(SUPER_ADMIN_OPS)
    return best_tier, can_export, sorted(ops)


def fields(ds: Dataset) -> list[str]:
    return [str(c["name"]) for c in ds.columns_json or [] if isinstance(c, dict) and c.get("name")]


def _normalize_attr_values(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(v).strip() for v in raw if v is not None and str(v).strip()]
    if raw is not None and str(raw).strip():
        return [str(raw).strip()]
    return []


def extract_column_names(expr: str) -> set[str] | None:
    """Extract casefolded physical column names referenced by expr via sqlglot AST.

    Returns ``None`` on parse failure so callers can fail closed (treat as restricted).
    """
    cleaned = (expr or "").strip()
    if not cleaned:
        return None
    try:
        import sqlglot
        from sqlglot import exp

        node = sqlglot.parse_one(cleaned)
        cols = {c.name.strip().strip('"`').casefold() for c in node.find_all(exp.Column) if c.name}
        if not cols:
            # Literal or bare constant expression without column ref -> treat conservatively
            return None
        return cols
    except Exception:
        return None


def classified_columns_for(ds: Dataset, cfg: Config) -> set[str]:
    """Return casefolded set of explicitly classified columns for ds (fail-closed).

    If ``cfg.dataset_classified`` lacks an entry or stores an empty list AND no policy exists,
    returns ``set()`` so ALL columns default to ``deny`` across ALL tiers including ``admin``.
    """
    key = str(ds.id)
    if key in cfg.dataset_classified:
        return {c.casefold() for c in cfg.dataset_classified[key]}
    policies = [p for p in cfg.policies if p.dataset == ds.id]
    if policies:
        return {c.casefold() for p in policies for c in p.columns}
    return set()


def decision(
    ds: Dataset,
    cfg: Config,
    member: Membership,
    roles: list[str],
    *,
    has_admin_tier: bool,
) -> dict[str, Any]:
    """Evaluate effective row scope and strictest CLS rules for (user, dataset)."""
    ds_fields = fields(ds)
    policies = [p for p in cfg.policies if p.role in roles and p.dataset == ds.id]
    policy_roles = {p.role for p in policies}

    # Admin-tier roles without an explicit policy on this dataset grant default all_rows,
    # while STILL denying any newly added/unclassified column when an inventory exists.
    admin_default_roles = [
        r
        for r in roles
        if (rd := role_def(cfg, r)) is not None and rd.tier == "admin" and r not in policy_roles
    ]
    if not admin_default_roles and has_admin_tier and not policies:
        admin_default_roles = [r for r in roles if r != "super_admin"][:1]

    if not policies and not admin_default_roles:
        return {"reason": "未获得数据集授权"}

    classified_set = classified_columns_for(ds, cfg)
    grants: list[dict[str, Any]] = []
    valid_groups: list[list[dict[str, Any]]] = []
    unrestricted = False
    all_missing_attrs: list[str] = []

    for r in admin_default_roles:
        unrestricted = True
        admin_cols = {
            col: ("allow" if col.casefold() in classified_set else "deny")
            for col in ds_fields
        }
        grants.append(
            {
                "role": r,
                "mode": "all_rows",
                "terms": [],
                "missing_attrs": [],
                "default_allow": True,
                "columns": admin_cols,
            }
        )

    for p in policies:
        if p.mode == "all_rows":
            unrestricted = True
            grants.append(
                {
                    "role": p.role,
                    "mode": "all_rows",
                    "terms": [],
                    "missing_attrs": [],
                    "default_allow": False,
                    "columns": dict(p.columns),
                }
            )
            continue

        # by_attributes: AND across all filters; fail-closed (0 rows for THIS role) if any missing.
        terms: list[dict[str, Any]] = []
        missing: list[str] = []
        for flt in p.filters:
            if flt.attribute not in cfg.attributes:
                missing.append(flt.attribute)
                continue
            vals = _normalize_attr_values(member.values.get(flt.attribute))
            if not vals:
                missing.append(flt.attribute)
                continue
            terms.append({"column": flt.column, "attribute": flt.attribute, "values": vals})

        if missing:
            all_missing_attrs.extend(missing)
            grants.append(
                {
                    "role": p.role,
                    "mode": "empty",
                    "terms": [],
                    "missing_attrs": missing,
                    "default_allow": False,
                    "columns": dict(p.columns),
                }
            )
        else:
            valid_groups.append(terms)
            grants.append(
                {
                    "role": p.role,
                    "mode": "by_attributes",
                    "terms": terms,
                    "missing_attrs": [],
                    "default_allow": False,
                    "columns": dict(p.columns),
                }
            )

    if unrestricted:
        row_mode = "all_rows"
        effective_groups: list[list[dict[str, Any]]] = []
    elif valid_groups:
        row_mode = "filtered"
        effective_groups = valid_groups
    else:
        # All granting roles lacked required attributes -> fail-closed 0 rows!
        row_mode = "empty"
        effective_groups = []

    # Strictest CLS merge across ALL granting roles (deny > mask_partial > allow).
    # Columns absent from classified inventory or an explicit policy default to "deny".
    all_cols = list(dict.fromkeys([*ds_fields, *(c for g in grants for c in g["columns"])]))
    effective_columns: dict[str, str] = {}
    unclassified_columns: list[str] = []
    for col in ds_fields:
        is_unclassified = col.casefold() not in classified_set or any(
            not g["default_allow"] and col not in g["columns"] for g in grants
        )
        if is_unclassified:
            unclassified_columns.append(col)
    for col in all_cols:
        levels: list[str] = []
        for g in grants:
            if col.casefold() not in classified_set:
                levels.append("deny")
            elif g["default_allow"]:
                levels.append(g["columns"].get(col, "deny"))
            else:
                levels.append(g["columns"].get(col, "deny"))
        effective_columns[col] = max(levels, key=lambda lv: CLS_SEVERITY.get(lv, 2))

    return {
        "row_mode": row_mode,
        "groups": effective_groups,
        "grants": grants,
        "columns": effective_columns,
        "unclassified_columns": unclassified_columns,
        "missing_attrs": list(dict.fromkeys(all_missing_attrs)) if row_mode == "empty" else [],
        "fields": ds_fields,
        "domain": str(ds.domain_id),
    }


def rules_for(scope: dict[str, Any] | None) -> tuple[list[RLSPredicateRule], list[CLSRule]]:
    """Compile a dataset decision dict into QueryGuardrail RLS and CLS rules."""
    if not scope:
        return [], []
    row_mode = scope.get("row_mode", "empty")
    if row_mode == "all_rows":
        rls: list[RLSPredicateRule] = []
    elif row_mode == "filtered":
        groups = scope.get("groups") or []
        rls = [
            RLSPredicateRule(
                policy_name="属性行级过滤",
                predicate_json={},
                scope={"mode": "filtered" if groups else "empty", "groups": groups},
            )
        ]
    else:
        # Fail-closed: empty scope -> 1 = 0 (0 rows).
        rls = [
            RLSPredicateRule(
                policy_name="缺属性保护（0 行）",
                predicate_json={},
                scope={"mode": "empty", "groups": []},
            )
        ]

    cls: list[CLSRule] = []
    for col, level in (scope.get("columns") or {}).items():
        if level == "allow":
            continue
        action = "mask_partial" if level == "mask_partial" else "deny"
        cls.append(CLSRule(column_name=col, action=action))
    return rls, cls


async def restricted_columns_by_dataset(
    db: AsyncSession,
    *,
    tenant_id: UUID | None,
    dataset_ids: list[UUID] | None = None,
) -> dict[UUID, set[str]]:
    """Return lowercase column names restricted (non-allow or unclassified) by any policy."""
    state_stmt = select(AccessState)
    ds_stmt = select(Dataset)
    if tenant_id is not None:
        state_stmt = state_stmt.where(AccessState.tenant_id == tenant_id)
        ds_stmt = ds_stmt.where(Dataset.tenant_id == tenant_id)
    if dataset_ids is not None:
        if not dataset_ids:
            return {}
        ds_stmt = ds_stmt.where(Dataset.id.in_(dataset_ids))

    states = {
        s.tenant_id: Config.model_validate(s.config or {}) for s in await db.scalars(state_stmt)
    }
    restricted: dict[UUID, set[str]] = {}
    for ds in await db.scalars(ds_stmt):
        cfg = states.get(ds.tenant_id)
        ds_cols = fields(ds)
        if cfg is None:
            if ds_cols:
                restricted[ds.id] = {col.casefold() for col in ds_cols}
            continue
        policies = [p for p in cfg.policies if p.dataset == ds.id]
        classified_set = classified_columns_for(ds, cfg)
        bad: set[str] = set()
        for col in ds_cols:
            if col.casefold() not in classified_set:
                bad.add(col.casefold())
        for p in policies:
            for col in ds_cols:
                if p.columns.get(col, "deny") != "allow":
                    bad.add(col.casefold())
            for col, level in p.columns.items():
                if level != "allow":
                    bad.add(col.casefold())
        if bad:
            restricted[ds.id] = bad
    return restricted


async def invalidate_dataset_policies(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    dataset_id: UUID,
    actor: str,
    reason: str = "物理绑定变更·重置授权",
) -> None:
    """Pause/clear old policies & classified columns when a dataset's physical binding changes."""
    state = await db.scalar(
        select(AccessState)
        .where(AccessState.tenant_id == tenant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if state is None:
        state = AccessState(tenant_id=tenant_id, revision=0, config={})
        db.add(state)
    cfg = Config.model_validate(state.config or {})
    affected_roles = {p.role for p in cfg.policies if p.dataset == dataset_id}
    cfg.policies = [p for p in cfg.policies if p.dataset != dataset_id]
    # Explicit empty list forces ALL columns (even for admin) to default to "deny" until reviewed.
    cfg.dataset_classified[str(dataset_id)] = []
    state.config = cfg.model_dump(mode="json")
    state.revision += 1
    db.add(
        AccessChange(
            tenant_id=tenant_id,
            revision=state.revision,
            actor=actor,
            action=reason,
            target=str(dataset_id),
        )
    )
    if affected_roles:
        role_ids = list(
            await db.scalars(
                select(Role.id).where(
                    Role.tenant_id == tenant_id,
                    Role.scope == "tenant",
                    Role.name.in_(affected_roles),
                )
            )
        )
        if role_ids:
            uid_rows = sorted(
                set(
                    await db.scalars(
                        select(UserRole.user_id)
                        .join(User, User.id == UserRole.user_id)
                        .where(User.tenant_id == tenant_id, UserRole.role_id.in_(role_ids))
                    )
                )
            )
            if uid_rows:
                # Lock affected users in ascending ID order to serialize with /auth/refresh.
                await db.execute(
                    select(User.id)
                    .where(User.id.in_(uid_rows))
                    .order_by(User.id.asc())
                    .with_for_update()
                )
                await db.execute(
                    update(RefreshToken)
                    .where(
                        RefreshToken.tenant_id == tenant_id,
                        RefreshToken.user_id.in_(uid_rows),
                        RefreshToken.revoked_at.is_(None),
                    )
                    .values(revoked_at=utc_now())
                )
    await db.flush()


async def register_dataset_classified_columns(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    dataset_id: UUID,
    column_names: list[str],
) -> None:
    """Initialize baseline classified columns so later schema-drift additions default deny."""
    state = await db.scalar(
        select(AccessState)
        .where(AccessState.tenant_id == tenant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if state is None:
        state = AccessState(tenant_id=tenant_id, revision=0, config={})
        db.add(state)
    cfg = Config.model_validate(state.config or {})
    if str(dataset_id) not in cfg.dataset_classified:
        cfg.dataset_classified[str(dataset_id)] = sorted(
            {c.strip() for c in column_names if c and c.strip()}
        )
        state.config = cfg.model_dump(mode="json")
        state.revision += 1
        await db.flush()


async def sync_member_attributes(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    user_id: UUID,
    values: dict[str, list[str]],
    actor: str = "oidc_sync",
) -> int:
    """Replace a user's multi-value attributes atomically (reusable hook for OIDC sync)."""
    state = await db.scalar(
        select(AccessState)
        .where(AccessState.tenant_id == tenant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if state is None:
        state = AccessState(tenant_id=tenant_id, revision=0, config={})
        db.add(state)
    cfg = Config.model_validate(state.config or {})
    cleaned: dict[str, list[str]] = {}
    for k, raw in values.items():
        if k not in cfg.attributes:
            continue
        items = _normalize_attr_values(raw)
        if items:
            opts = cfg.attributes[k].options
            cleaned[k] = [v for v in items if not opts or v in opts]
    cfg.members[str(user_id)] = Membership(values=cleaned)
    state.config = cfg.model_dump(mode="json")
    state.revision += 1
    db.add(
        AccessChange(
            tenant_id=tenant_id,
            revision=state.revision,
            actor=actor,
            action="同步属性",
            target=str(user_id),
        )
    )
    await db.flush()
    return state.revision


async def build_context(
    db: AsyncSession,
    user: User,
    roles: list[str],
    *,
    home_tenant: Tenant | None = None,
    acting_tenant: Tenant | None = None,
    tenant_count: int = 1,
) -> UserSecurityContext:
    scope_tenant = acting_tenant or home_tenant
    effective_tenant_id = scope_tenant.id if scope_tenant is not None else user.tenant_id
    is_delegated = (
        home_tenant is not None
        and acting_tenant is not None
        and acting_tenant.id != home_tenant.id
    )
    state = await db.get(AccessState, effective_tenant_id)
    cfg = Config.model_validate(state.config if state else {})
    member = cfg.members.get(str(user.id)) or Membership()

    # Delegated context is unconditionally restricted to platform governance identity,
    # stripping ALL home-tenant business roles regardless of caller-supplied role list.
    effective_roles = ["super_admin"] if is_delegated else list(roles)

    best_tier, can_export, caps = merged_capabilities(
        cfg,
        effective_roles,
        is_delegated_super_admin=is_delegated,
    )
    has_admin_tier = best_tier == "admin"

    domains: set[UUID] = set()
    scopes: dict[UUID, dict[str, Any]] = {}
    rejected: dict[UUID, str] = {}

    if DATA_OPS.intersection(caps):
        policy_ds_ids = {p.dataset for p in cfg.policies if p.role in effective_roles}
        stmt = (
            select(Dataset, DataSource)
            .join(Domain, Dataset.domain_id == Domain.id)
            .join(DataSource, Dataset.datasource_id == DataSource.id)
            .where(
                Dataset.tenant_id == effective_tenant_id,
                Domain.tenant_id == effective_tenant_id,
                DataSource.tenant_id == effective_tenant_id,
                Dataset.is_active.is_(True),
                Domain.is_active.is_(True),
                DataSource.is_active.is_(True)
                | (DataSource.last_test_status == "seed_placeholder"),
            )
        )
        if not has_admin_tier:
            if not policy_ds_ids:
                stmt = stmt.where(Dataset.id.in_([]))
            else:
                stmt = stmt.where(Dataset.id.in_(policy_ds_ids))

        for ds, source in (await db.execute(stmt)).all():
            owner = (source.connection_meta_json or {}).get("owner_id")
            if (owner or source.engine_type.lower() == "duckdb") and str(owner) != str(user.id):
                continue
            result = decision(ds, cfg, member, effective_roles, has_admin_tier=has_admin_tier)
            if "reason" in result:
                rejected[ds.id] = result["reason"]
                continue
            domains.add(ds.domain_id)
            result["source"] = str(ds.datasource_id)
            scopes[ds.id] = result

    return UserSecurityContext(
        user_id=user.id,
        tenant_id=home_tenant.id if home_tenant is not None else user.tenant_id,
        tenant_code=home_tenant.code if home_tenant is not None else "default",
        tenant_name=home_tenant.name if home_tenant is not None else "默认租户",
        acting_tenant_id=scope_tenant.id if scope_tenant is not None else user.tenant_id,
        acting_tenant_code=scope_tenant.code if scope_tenant is not None else "default",
        acting_tenant_name=scope_tenant.name if scope_tenant is not None else "默认租户",
        tenant_count=tenant_count,
        multi_tenant_enabled=tenant_count > 1,
        username=user.username,
        email=user.email,
        roles=effective_roles,
        tier=best_tier,
        can_export=can_export,
        attributes_json=dict(member.values),
        allowed_domain_ids=sorted(domains),
        capabilities=caps,
        scopes=scopes,
        rejected=rejected,
        revision=state.revision if state else 0,
        properties=dict(member.values),
    )
