"""Compile one authenticated principal's tenant-scoped resource scopes for every consumer."""

import hashlib
import json
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AccessState, Dataset, DataSource, Domain, Tenant, User
from app.modules.access.models import Config, Groups, Membership
from app.modules.query_guard.contracts import CLSRule, RLSPredicateRule, UserSecurityContext

MANAGEMENT = ["governance:manage", "datasources:manage", "semantic:manage"]
LEGACY = [
    "chat:ask",
    "explorer:read_registered",
    "dashboard:read",
    "results:export",
    "semantic:read",
    "files:upload",
    "trace:read",
]
SUPER_ADMIN_OPS = [
    "platform:manage_tenants",
    *MANAGEMENT,
    "chat:ask",
    "chat:unmodeled_query",
    "explorer:read_registered",
    "explorer:browse_raw",
    "dashboard:read",
    "results:export",
    "semantic:read",
    "files:upload",
    "trace:read",
    "trace:view_dev",
]
DATA_OPS = {"chat:ask", "explorer:read_registered", "dashboard:read", "semantic:read"}


def operations(cfg: Config, role: str) -> list[str]:
    if role == "super_admin":
        return SUPER_ADMIN_OPS.copy()
    if role == "admin":
        return MANAGEMENT.copy()
    if role in cfg.operations:
        return list(cfg.operations[role])
    if role.startswith("v2_"):
        return []
    result = LEGACY.copy()
    if role in ("analyst", "data_steward"):
        result.append("semantic:edit_authorized")
    if role in ("developer", "engineer", "security_auditor", "auditor"):
        result.append("trace:view_dev")
    return result


def fields(ds: Dataset) -> list[str]:
    return [str(c["name"]) for c in ds.columns_json or [] if isinstance(c, dict) and c.get("name")]


def binding(ds: Dataset) -> str:
    data = [
        str(ds.domain_id),
        str(ds.datasource_id),
        ds.source_schema,
        ds.source_table,
        ds.columns_json,
    ]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def ancestors(cfg: Config, name: str) -> list[str]:
    path = []
    current: str | None = name
    while current:
        if current in path or current not in cfg.organizations:
            raise ValueError("组织层级存在循环或未知上级")
        path.append(current)
        current = cfg.organizations[current].parent
    return path


def resolve_groups(groups: Groups, cfg: Config, member: Membership) -> list[list[dict[str, Any]]]:
    resolved = []
    for group in groups:
        terms = []
        for term in group:
            key = term.key or ""
            if term.source == "constant":
                values = [key]
            elif term.source == "attribute":
                val = member.values.get(key)
                if not val or key not in cfg.attributes:
                    raise ValueError(f"缺少必要属性「{key}」")
                values = [val]
            else:
                orgs = member.orgs[:1] if term.source == "primary" else member.orgs
                if not orgs:
                    raise ValueError("缺少所属组织")
                if term.source == "tree":
                    orgs = [n for n in cfg.organizations if set(ancestors(cfg, n)) & set(orgs)]
                codes = [cfg.organizations[n].code for n in orgs]
                if not all(codes):
                    raise ValueError("请先映射所属组织的业务编码")
                values = [str(code) for code in codes]
            terms.append({"column": term.column, "values": values})
        resolved.append(terms)
    return resolved


def decision(
    ds: Dataset, cfg: Config, member: Membership, roles: list[str], legacy: bool
) -> dict[str, Any]:
    rules = [p for p in cfg.policies if p.role in roles and p.dataset == ds.id]
    grants = []
    bans = []
    for p in rules:
        if p.binding != binding(ds):
            return {"reason": "资源或字段映射已变化，请重新确认"}
        try:
            allow = resolve_groups(p.allow, cfg, member)
            deny = resolve_groups(p.deny, cfg, member)
        except ValueError as e:
            return {"reason": str(e)}
        if p.all_rows or allow:
            grants.append(dict(role=p.role, groups=allow, columns=p.columns))
        if deny:
            bans.append(dict(role=p.role, groups=deny))
    if not grants and legacy and not rules:
        grants.append(dict(role="原有显式域授权", groups=[], columns={}))
    if not grants:
        return {"reason": "未获得数据集授权", "bans": bans}
    # Protect new, unclassified columns, including physical schema drift in explorer.
    return dict(
        grants=grants,
        bans=bans,
        fields=fields(ds),
        legacy=legacy and not rules,
        domain=str(ds.domain_id),
        binding=binding(ds),
    )


def rules_for(scope: dict[str, Any]) -> tuple[list[RLSPredicateRule], list[CLSRule]]:
    if scope.get("legacy") or not scope:
        return [], []
    grants = scope["grants"]
    allow = [g for grant in grants for g in grant["groups"]]
    deny = [g for ban in scope["bans"] for g in ban["groups"]]
    unrestricted = any(not g["groups"] for g in grants)
    rls = (
        []
        if unrestricted and not deny
        else [
            RLSPredicateRule(
                policy_name="V2 角色范围",
                predicate_json={},
                scope={"allow": [] if unrestricted else allow, "deny": deny},
            )
        ]
    )
    cls = []
    for col in scope["fields"]:
        levels = [g["columns"].get(col, "deny") for g in grants]
        if all(x == "allow" for x in levels):
            continue
        if all(x == "deny" for x in levels):
            cls.append(CLSRule(column_name=col, action="deny"))
        else:
            cls.append(
                CLSRule(
                    column_name=col,
                    action="mask_partial",
                    conditions=[
                        dict(level=x, groups=g["groups"])
                        for x, g in zip(levels, grants, strict=True)
                        if x != "allow"
                    ],
                )
            )
    return rls, cls


def merge_protections(extra: list[CLSRule], protected: set[str]) -> list[CLSRule]:
    """Never let a conditional projection relax an unconditional legacy mask."""
    return [
        CLSRule(column_name=c.column_name, action="deny")
        if c.conditions and c.column_name.casefold() in protected
        else c
        for c in extra
    ]


async def build_context(
    db: AsyncSession,
    user: User,
    roles: list[str],
    old_domains: list[UUID],
    *,
    home_tenant: Tenant | None = None,
    acting_tenant: Tenant | None = None,
) -> UserSecurityContext:
    scope_tenant = acting_tenant or home_tenant
    effective_tenant_id = scope_tenant.id if scope_tenant is not None else user.tenant_id
    state = await db.get(AccessState, effective_tenant_id)
    cfg = Config.model_validate(state.config if state else {})
    member = cfg.members.get(str(user.id))
    caps = sorted({op for role in roles for op in operations(cfg, role)})
    is_super = "super_admin" in roles
    # Never inherit the legacy tenant administrator's wildcard. Saving an account in V2
    # retires positive V1 ACLs for that principal, never its protective RLS/CLS.
    # Platform super_admin keeps active-domain visibility within the acting tenant.
    legacy = (
        set(old_domains)
        if is_super or (member is None and DATA_OPS.intersection(caps))
        else set()
    )
    ids = {p.dataset for p in cfg.policies if p.role in roles}
    domains: set[UUID] = set(legacy)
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
                Dataset.domain_id.in_(legacy) | Dataset.id.in_(ids),
            )
        )
        for ds, source in (await db.execute(stmt)).all():
            owner = (source.connection_meta_json or {}).get("owner_id")
            if (owner or source.engine_type.lower() == "duckdb") and str(owner) != str(user.id):
                continue
            result = decision(
                ds, cfg, member or Membership(), roles, is_super or ds.domain_id in legacy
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
        username=user.username,
        email=user.email,
        roles=roles,
        attributes_json=dict(user.attributes_json or {}),
        allowed_domain_ids=sorted(domains),
        capabilities=caps,
        scopes=scopes,
        rejected=rejected,
        revision=state.revision if state else 0,
        organizations=member.orgs if member else [],
        properties=member.values if member else {},
    )
