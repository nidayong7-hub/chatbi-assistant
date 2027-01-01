"""Compile one authenticated principal's tenant-scoped permissions and data scopes (V3).

Orthogonal 3-part model:
1. Functional identity (single built-in role): ``viewer`` < ``analyst`` < ``admin``
   (plus platform ``super_admin``).
2. Data permission groups (``data_groups``): domain-level batch grants + optional per-dataset
   overrides, unified row rules with ``when_column_absent`` policy, sensitive-first column rules,
   and group-level ``can_export``.
3. Multi-value user labels (``members[uid].values``): feed row filters; fail-closed per group
   when a required label is missing or empty.

Merge semantics across multiple data groups:
- Functional tier: single identity (highest if legacy multiple built-ins exist)
- Global export operation: OR across groups; dataset export: only groups covering that dataset
  (``admin`` always permits ``results:export``)
- Visible datasets: union across groups (``admin`` defaults to all active tenant datasets)
- Row rules (same dataset): OR across granting groups
- Column rules (same dataset): strictest wins (``deny`` > ``mask_partial`` > ``allow``);
  ordinary columns default to ``allow``; ``admin`` is never locked out by unreviewed columns.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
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
    Dimension,
    Domain,
    RefreshToken,
    Tenant,
    User,
)
from app.modules.access.models import (
    Config,
    DataGroup,
    MemberBinding,
    Tier,
)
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

TIER_OPS: dict[Tier, tuple[str, ...]] = {
    "viewer": VIEWER_OPS,
    "analyst": ANALYST_OPS,
    "admin": ADMIN_OPS,
}

BUILTIN_TIERS: frozenset[str] = frozenset(TIER_OPS.keys())
DATA_OPS = {"chat:ask", "explorer:read_registered", "dashboard:read", "semantic:read"}


def resolve_tier(roles: list[str]) -> Tier | None:
    """Resolve the single functional tier from built-in tenant role names."""
    best: Tier | None = None
    for r in roles:
        tier_val: Tier | None = (
            "admin"
            if r == "admin"
            else "analyst"
            if r == "analyst"
            else "viewer"
            if r == "viewer"
            else None
        )
        if tier_val is not None and (best is None or TIER_ORDER[tier_val] > TIER_ORDER[best]):
            best = tier_val
    return best


def operations_for_tier(tier: Tier | None, *, can_export: bool = False) -> list[str]:
    """Return operation strings granted by a functional tier + export flag."""
    if tier is None:
        return []
    ops = list(TIER_OPS[tier])
    if can_export and "results:export" not in ops:
        ops.append("results:export")
    return ops


def merged_capabilities(
    cfg: Config,
    roles: list[str],
    member: MemberBinding | None = None,
    *,
    is_delegated_super_admin: bool = False,
) -> tuple[Tier | None, bool, list[str]]:
    """Compute functional tier, export permission, and operation list.

    When a platform super_admin acts in a delegated tenant via X-Tenant-Id, ALL home-tenant
    business roles & groups are ignored: only platform:manage_tenants + governance:manage apply.
    """
    is_super = "super_admin" in roles
    if is_super and is_delegated_super_admin:
        return None, False, sorted({*SUPER_ADMIN_OPS, "governance:manage"})

    best_tier = resolve_tier(roles)
    if best_tier is None:
        if is_super:
            return None, False, list(SUPER_ADMIN_OPS)
        return None, False, []

    group_export = bool(
        member
        and any(cfg.data_groups[gid].can_export for gid in member.groups if gid in cfg.data_groups)
    )
    can_export = (best_tier == "admin") or group_export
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


def match_column_pattern(col_name: str, pattern: str) -> bool:
    """Case-insensitive exact or wildcard (``*`` / ``?``) column matcher."""
    pat = pattern.strip().casefold()
    if not pat:
        return False
    target = col_name.strip().casefold()
    if "*" in pat or "?" in pat:
        return fnmatchcase(target, pat)
    return target == pat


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
            return None
        return cols
    except Exception:
        return None


def group_covers_dataset(group: DataGroup, ds: Dataset) -> bool:
    """Return True if ``group`` grants access to ``ds`` via domain grant or extra_datasets."""
    if ds.id in group.extra_datasets:
        return True
    for dg in group.domains:
        if dg.domain_id != ds.domain_id:
            continue
        if dg.include_future:
            if ds.id not in dg.exclude_datasets:
                return True
        else:
            if ds.id in dg.include_datasets and ds.id not in dg.exclude_datasets:
                return True
    return False


def group_required_attributes(group: DataGroup) -> list[str]:
    """Return deduplicated attribute names referenced by a data group's row rules/overrides."""
    attrs: list[str] = []
    if group.row_rule.mode == "by_attributes":
        for cond in group.row_rule.conditions:
            if cond.attribute not in attrs:
                attrs.append(cond.attribute)
    for ov in group.overrides.values():
        if ov.row_mode == "by_attributes":
            for flt in ov.filters:
                if flt.attribute not in attrs:
                    attrs.append(flt.attribute)
    return attrs


def group_dataset_row_match(group: DataGroup, ds: Dataset) -> dict[str, Any]:
    """Inspect how a group's row rule matches a dataset (used for UI coverage summaries)."""
    ds_fields = fields(ds)
    field_by_cf = {c.casefold(): c for c in ds_fields}
    ov = group.overrides.get(str(ds.id))
    if ov and ov.row_mode != "inherit":
        return {
            "source": "override",
            "row_mode": ov.row_mode,
            "matched_columns": [field_by_cf.get(f.column.casefold(), f.column) for f in ov.filters],
            "absent_attributes": [],
        }
    if group.row_rule.mode == "all_rows":
        return {
            "source": "group",
            "row_mode": "all_rows",
            "matched_columns": [],
            "absent_attributes": [],
        }
    matched_cols: list[str] = []
    absent_attrs: list[str] = []
    for cond in group.row_rule.conditions:
        phys = next(
            (
                field_by_cf[mc.casefold()]
                for mc in cond.match_columns
                if mc.casefold() in field_by_cf
            ),
            None,
        )
        if phys is not None:
            matched_cols.append(phys)
        else:
            absent_attrs.append(cond.attribute)
    return {
        "source": "group",
        "row_mode": "by_attributes",
        "matched_columns": matched_cols,
        "absent_attributes": absent_attrs,
    }


def sensitive_columns_for_group(
    group: DataGroup,
    ds_fields: list[str],
    semantic_sensitive: set[str] | None = None,
) -> dict[str, str]:
    """Compute per-column protection levels for one group & dataset."""
    sens_cf = {c.casefold() for c in (semantic_sensitive or set())}
    col_levels: dict[str, str] = {col: "allow" for col in ds_fields}
    if group.column_rule.sensitive_action != "allow":
        for col in ds_fields:
            if col.casefold() in sens_cf or any(
                match_column_pattern(col, pat) for pat in group.column_rule.match_columns
            ):
                col_levels[col] = group.column_rule.sensitive_action
    return col_levels


def decision(
    ds: Dataset,
    cfg: Config,
    member: MemberBinding,
    roles: list[str],
    *,
    has_admin_tier: bool,
    sensitive_cols: set[str] | None = None,
) -> dict[str, Any]:
    """Evaluate effective row scope and strictest CLS rules for (user, dataset)."""
    ds_fields = fields(ds)
    exact_fields = set(ds_fields)
    field_by_cf: dict[str, str] = {}
    for col in ds_fields:
        field_by_cf.setdefault(col.casefold(), col)

    def _resolve_col(name: str) -> str | None:
        if name in exact_fields:
            return name
        return field_by_cf.get(name.casefold())

    sens_cf = {c.casefold() for c in (sensitive_cols or set())}

    covering_groups: list[DataGroup] = []
    seen_gids: set[str] = set()
    for gid in member.groups:
        if gid in seen_gids:
            continue
        seen_gids.add(gid)
        grp = cfg.data_groups.get(gid)
        if grp is not None and group_covers_dataset(grp, ds):
            covering_groups.append(grp)

    if not covering_groups and not has_admin_tier:
        return {"reason": "未获得数据集授权"}

    # Non-blocking schema-drift reminder: columns not yet in known_columns baseline.
    known_raw = cfg.known_columns.get(str(ds.id))
    known_cf = {c.casefold() for c in known_raw} if known_raw is not None else None
    unreviewed_columns = (
        [col for col in ds_fields if col.casefold() not in known_cf] if known_cf is not None else []
    )

    grants: list[dict[str, Any]] = []
    valid_groups: list[list[dict[str, Any]]] = []
    unrestricted = False
    all_missing_attrs: list[str] = []
    absent_blocked_any = False

    # Tenant admin defaults to all_rows & all modeled columns visible (never locked out).
    if has_admin_tier:
        unrestricted = True
        grants.append(
            {
                "role": "admin",
                "group_id": "__admin_default__",
                "group_name": "租户管理员默认",
                "mode": "all_rows",
                "terms": [],
                "missing_attrs": [],
                "absent_attrs": [],
                "absent_columns_allowed": False,
                "default_allow": True,
                "columns": {col: "allow" for col in ds_fields},
            }
        )

    for grp in covering_groups:
        ov = grp.overrides.get(str(ds.id))
        g_cols = sensitive_columns_for_group(grp, ds_fields, sens_cf)
        if ov and ov.columns:
            for ocol, olevel in ov.columns.items():
                phys = _resolve_col(ocol)
                if phys is not None:
                    g_cols[phys] = olevel

        # Evaluate row rule (override takes precedence over group default)
        if ov and ov.row_mode == "deny_all":
            grants.append(
                {
                    "role": grp.name,
                    "group_id": grp.id,
                    "group_name": grp.name,
                    "mode": "empty",
                    "terms": [],
                    "missing_attrs": [],
                    "absent_attrs": [],
                    "absent_columns_allowed": False,
                    "default_allow": False,
                    "columns": g_cols,
                }
            )
            continue

        if ov and ov.row_mode == "all_rows":
            unrestricted = True
            grants.append(
                {
                    "role": grp.name,
                    "group_id": grp.id,
                    "group_name": grp.name,
                    "mode": "all_rows",
                    "terms": [],
                    "missing_attrs": [],
                    "absent_attrs": [],
                    "absent_columns_allowed": False,
                    "default_allow": False,
                    "columns": g_cols,
                }
            )
            continue

        if ov and ov.row_mode == "by_attributes":
            terms: list[dict[str, Any]] = []
            missing: list[str] = []
            absent: list[str] = []
            for flt in ov.filters:
                phys = _resolve_col(flt.column)
                if phys is None:
                    absent.append(flt.attribute)
                    continue
                if flt.attribute not in cfg.attributes:
                    missing.append(flt.attribute)
                    continue
                vals = _normalize_attr_values(member.values.get(flt.attribute))
                if not vals:
                    missing.append(flt.attribute)
                    continue
                terms.append({"column": phys, "attribute": flt.attribute, "values": vals})
            if absent or missing or not terms:
                all_missing_attrs.extend(missing)
                grants.append(
                    {
                        "role": grp.name,
                        "group_id": grp.id,
                        "group_name": grp.name,
                        "mode": "empty",
                        "terms": [],
                        "missing_attrs": missing,
                        "absent_attrs": absent,
                        "absent_columns_allowed": False,
                        "default_allow": False,
                        "columns": g_cols,
                    }
                )
            else:
                valid_groups.append(terms)
                grants.append(
                    {
                        "role": grp.name,
                        "group_id": grp.id,
                        "group_name": grp.name,
                        "mode": "by_attributes",
                        "terms": terms,
                        "missing_attrs": [],
                        "absent_attrs": [],
                        "absent_columns_allowed": False,
                        "default_allow": False,
                        "columns": g_cols,
                    }
                )
            continue

        # Inherit group.row_rule
        if grp.row_rule.mode == "all_rows":
            unrestricted = True
            grants.append(
                {
                    "role": grp.name,
                    "group_id": grp.id,
                    "group_name": grp.name,
                    "mode": "all_rows",
                    "terms": [],
                    "missing_attrs": [],
                    "absent_attrs": [],
                    "absent_columns_allowed": False,
                    "default_allow": False,
                    "columns": g_cols,
                }
            )
            continue

        # Group by_attributes
        terms = []
        missing = []
        absent = []
        for cond in grp.row_rule.conditions:
            phys = next(
                (
                    resolved
                    for mc in cond.match_columns
                    if (resolved := _resolve_col(mc)) is not None
                ),
                None,
            )
            if phys is None:
                absent.append(cond.attribute)
                continue
            if cond.attribute not in cfg.attributes:
                missing.append(cond.attribute)
                continue
            vals = _normalize_attr_values(member.values.get(cond.attribute))
            if not vals:
                missing.append(cond.attribute)
                continue
            terms.append({"column": phys, "attribute": cond.attribute, "values": vals})

        if absent and grp.row_rule.when_column_absent == "deny_all":
            absent_blocked_any = True
            grants.append(
                {
                    "role": grp.name,
                    "group_id": grp.id,
                    "group_name": grp.name,
                    "mode": "empty",
                    "terms": [],
                    "missing_attrs": missing,
                    "absent_attrs": absent,
                    "absent_columns_allowed": False,
                    "default_allow": False,
                    "columns": g_cols,
                }
            )
        elif missing:
            all_missing_attrs.extend(missing)
            grants.append(
                {
                    "role": grp.name,
                    "group_id": grp.id,
                    "group_name": grp.name,
                    "mode": "empty",
                    "terms": [],
                    "missing_attrs": missing,
                    "absent_attrs": absent,
                    "absent_columns_allowed": False,
                    "default_allow": False,
                    "columns": g_cols,
                }
            )
        elif terms:
            valid_groups.append(terms)
            grants.append(
                {
                    "role": grp.name,
                    "group_id": grp.id,
                    "group_name": grp.name,
                    "mode": "by_attributes",
                    "terms": terms,
                    "missing_attrs": [],
                    "absent_attrs": absent,
                    "absent_columns_allowed": bool(absent),
                    "default_allow": False,
                    "columns": g_cols,
                }
            )
        else:
            # No condition column exists on this table & when_column_absent == "allow_all"
            unrestricted = True
            grants.append(
                {
                    "role": grp.name,
                    "group_id": grp.id,
                    "group_name": grp.name,
                    "mode": "all_rows",
                    "terms": [],
                    "missing_attrs": [],
                    "absent_attrs": absent,
                    "absent_columns_allowed": True,
                    "default_allow": False,
                    "columns": g_cols,
                }
            )

    if unrestricted:
        row_mode = "all_rows"
        effective_groups: list[list[dict[str, Any]]] = []
    elif valid_groups:
        row_mode = "filtered"
        effective_groups = valid_groups
    else:
        row_mode = "empty"
        effective_groups = []

    # Export is dataset-scoped: only a group that grants this dataset can grant its export.
    dataset_can_export = has_admin_tier or any(grp.can_export for grp in covering_groups)

    # Strictest CLS merge across ALL granting entries (deny > mask_partial > allow).
    effective_columns: dict[str, str] = {}
    for col in ds_fields:
        effective_columns[col] = max(
            (g["columns"].get(col, "allow") for g in grants),
            key=lambda lv: CLS_SEVERITY.get(lv, 0),
        )

    return {
        "row_mode": row_mode,
        "groups": effective_groups,
        "grants": grants,
        "can_export": dataset_can_export,
        "columns": effective_columns,
        # Never force-deny unclassified columns; expose non-blocking drift via unreviewed_columns.
        "unclassified_columns": [],
        "unreviewed_columns": unreviewed_columns,
        "missing_attrs": list(dict.fromkeys(all_missing_attrs)) if row_mode == "empty" else [],
        "absent_column_blocked": absent_blocked_any and row_mode == "empty",
        "absent_columns_allowed": any(g.get("absent_columns_allowed") for g in grants),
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
        missing = "、".join(scope.get("missing_attrs") or [])
        label = f"缺少标签「{missing}」（受控返回 0 行）" if missing else "受控空范围（0 行）"
        rls = [
            RLSPredicateRule(
                policy_name=label,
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


async def _load_semantic_sensitive_columns(
    db: AsyncSession,
    *,
    tenant_id: UUID | None,
    dataset_ids: list[UUID] | None = None,
) -> dict[UUID, set[str]]:
    """Load casefolded column names marked is_sensitive or no_egress in semantic dimensions."""
    stmt = select(Dimension.dataset_id, Dimension.column_expr).where(
        Dimension.is_active.is_(True),
        Dimension.is_sensitive.is_(True) | Dimension.no_egress.is_(True),
    )
    if tenant_id is not None:
        stmt = stmt.where(Dimension.tenant_id == tenant_id)
    if dataset_ids is not None:
        if not dataset_ids:
            return {}
        stmt = stmt.where(Dimension.dataset_id.in_(dataset_ids))
    out: dict[UUID, set[str]] = {}
    for ds_id, expr in (await db.execute(stmt)).all():
        cols = extract_column_names(expr)
        if cols:
            out.setdefault(ds_id, set()).update(cols)
    return out


async def restricted_columns_by_dataset(
    db: AsyncSession,
    *,
    tenant_id: UUID | None,
    dataset_ids: list[UUID] | None = None,
) -> dict[UUID, set[str]]:
    """Return lowercase column names restricted by any group or semantic sensitivity."""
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
    ds_list = list(await db.scalars(ds_stmt))
    sens_map = await _load_semantic_sensitive_columns(
        db,
        tenant_id=tenant_id,
        dataset_ids=[d.id for d in ds_list],
    )
    restricted: dict[UUID, set[str]] = {}
    for ds in ds_list:
        ds_cols = fields(ds)
        bad: set[str] = set(sens_map.get(ds.id, set()))
        cfg = states.get(ds.tenant_id)
        if cfg is not None:
            for grp in cfg.data_groups.values():
                if not group_covers_dataset(grp, ds):
                    continue
                col_levels = sensitive_columns_for_group(grp, ds_cols, sens_map.get(ds.id))
                ov = grp.overrides.get(str(ds.id))
                if ov and ov.columns:
                    field_by_cf = {c.casefold(): c for c in ds_cols}
                    for ocol, olevel in ov.columns.items():
                        phys = field_by_cf.get(ocol.casefold())
                        if phys is not None:
                            col_levels[phys] = olevel
                        elif olevel != "allow":
                            bad.add(ocol.casefold())
                for col, level in col_levels.items():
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
    reason: str = "物理绑定变更·重置单表覆盖",
) -> None:
    """Clear stale dataset overrides & reset baseline when physical binding changes."""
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
    ds_key = str(dataset_id)
    affected_group_ids: set[str] = set()
    for gid, grp in cfg.data_groups.items():
        changed = False
        if ds_key in grp.overrides:
            del grp.overrides[ds_key]
            changed = True
        if dataset_id in grp.extra_datasets:
            grp.extra_datasets = [x for x in grp.extra_datasets if x != dataset_id]
            changed = True
        for dg in grp.domains:
            if dataset_id in dg.include_datasets:
                dg.include_datasets = [x for x in dg.include_datasets if x != dataset_id]
                changed = True
        if changed:
            affected_group_ids.add(gid)

    cfg.known_columns[ds_key] = []
    if ds_key not in cfg.rebound_datasets:
        cfg.rebound_datasets.append(ds_key)
    state.config = cfg.model_dump(mode="json")
    state.revision += 1
    db.add(
        AccessChange(
            tenant_id=tenant_id,
            revision=state.revision,
            actor=actor,
            action=reason,
            target=ds_key,
        )
    )
    if affected_group_ids:
        uid_rows = sorted(
            {UUID(uid) for uid, m in cfg.members.items() if set(m.groups) & affected_group_ids}
        )
        if uid_rows:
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
    """Initialize known columns baseline so schema-drift additions trigger a reminder."""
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
    ds_key = str(dataset_id)
    if ds_key not in cfg.known_columns:
        cfg.known_columns[ds_key] = sorted({c.strip() for c in column_names if c and c.strip()})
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
    """Replace a user's multi-value labels atomically while preserving their data group bindings."""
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
    existing = cfg.members.get(str(user_id)) or MemberBinding()
    cfg.members[str(user_id)] = MemberBinding(groups=list(existing.groups), values=cleaned)
    state.config = cfg.model_dump(mode="json")
    state.revision += 1
    db.add(
        AccessChange(
            tenant_id=tenant_id,
            revision=state.revision,
            actor=actor,
            action="同步标签",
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
        home_tenant is not None and acting_tenant is not None and acting_tenant.id != home_tenant.id
    )
    state = await db.get(AccessState, effective_tenant_id)
    cfg = Config.model_validate(state.config if state else {})
    member = MemberBinding() if is_delegated else (cfg.members.get(str(user.id)) or MemberBinding())

    # Delegated context is unconditionally restricted to platform governance identity,
    # stripping ALL home-tenant business roles and data groups.
    effective_roles = ["super_admin"] if is_delegated else list(roles)

    best_tier, can_export, caps = merged_capabilities(
        cfg,
        effective_roles,
        member,
        is_delegated_super_admin=is_delegated,
    )
    has_admin_tier = best_tier == "admin"

    valid_group_ids = [gid for gid in member.groups if gid in cfg.data_groups]
    valid_group_names = [cfg.data_groups[gid].name for gid in valid_group_ids]

    domains: set[UUID] = set()
    scopes: dict[UUID, dict[str, Any]] = {}
    rejected: dict[UUID, str] = {}

    if DATA_OPS.intersection(caps):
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
        rows = (await db.execute(stmt)).all()
        sens_map = await _load_semantic_sensitive_columns(
            db,
            tenant_id=effective_tenant_id,
            dataset_ids=[ds.id for ds, _ in rows],
        )

        for ds, source in rows:
            owner = (source.connection_meta_json or {}).get("owner_id")
            if (owner or source.engine_type.lower() == "duckdb") and str(owner) != str(user.id):
                continue
            result = decision(
                ds,
                cfg,
                member,
                effective_roles,
                has_admin_tier=has_admin_tier,
                sensitive_cols=sens_map.get(ds.id),
            )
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
        data_groups=valid_group_ids,
        data_group_names=valid_group_names,
        attributes_json=dict(member.values),
        allowed_domain_ids=sorted(domains),
        capabilities=caps,
        scopes=scopes,
        rejected=rejected,
        revision=state.revision if state else 0,
        properties=dict(member.values),
    )
