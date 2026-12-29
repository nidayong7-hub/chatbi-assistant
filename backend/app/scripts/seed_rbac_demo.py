"""Idempotent RBAC/ABAC demo seed: 5 roles, 4 contrast accounts, domain/RLS/CLS policies.

Usage (from backend/):
    DEMO_SEED_PASSWORD='...' python -m app.scripts.seed_rbac_demo

Safety rules:
- Refuses to run with fallback dev passwords when APP_ENV is staging/production.
- Never overwrites an existing admin user's password unless SEED_RESET_ADMIN_PASSWORD=1.
- Reads live `region` values from the active `dws_sales_orders` dataset datasource when reachable.
- Fully idempotent: safe to re-run repeatedly without creating duplicate rows.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.db.models.auth import Role, User, UserRole
from app.db.models.datasources import DataSource
from app.db.models.governance import CLSPolicy, DomainPermission, RLSPolicy
from app.db.models.semantic import Dataset, Domain
from app.db.models.tenant import DEFAULT_TENANT_CODE, DEFAULT_TENANT_ID, DEFAULT_TENANT_NAME, Tenant
from app.db.session import dispose_db, get_session_factory, init_db
from app.modules.datasources.repository import DatasourceRepository
from app.modules.datasources.service import DatasourceService

logger = logging.getLogger("app.scripts.seed_rbac_demo")

# Env var supplying the demo account password (required in staging/production).
_DEMO_PASSWORD_ENV = "DEMO_RBAC_PASSWORD"  # noqa: S105
_LOCAL_DEFAULT_DEV_PASS = "ChatBI!Demo2026"  # noqa: S105

SYSTEM_ROLES: tuple[tuple[str, str, str], ...] = (
    ("super_admin", "平台超级管理员（管理全部租户与平台级配置）", "platform"),
    ("admin", "租户管理员（本租户全权限，含数据源、语义发布、治理台与研发 Trace）", "tenant"),
    ("analyst", "数据分析师（只读浏览授权主题域，支持受控探索与免 LLM 重算）", "tenant"),
    ("viewer", "业务查看员（仅限授权域认证指标查看，禁止裸表探索与研发 Trace）", "tenant"),
    ("data_steward", "数据管家（语义口径治理与审核）", "tenant"),
    ("developer", "平台研发（可检视本租户 Langfuse 全链路 Trace 与 DLP 审计）", "tenant"),
)

RLS_SALES_NAME = "销售大区行级隔离"
RLS_OMNI_NAME = "全渠道大区行级隔离"


@dataclass(frozen=True, slots=True)
class DemoUserSpec:
    username: str
    email: str
    display_name: str
    roles: tuple[str, ...]
    attributes: dict[str, Any]
    preserve_existing_password: bool = False


async def _ensure_tenant(
    session: AsyncSession,
    *,
    code: str = DEFAULT_TENANT_CODE,
    name: str = DEFAULT_TENANT_NAME,
) -> Tenant:
    existing = (
        await session.execute(select(Tenant).where(Tenant.code == code))
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    is_default = code == DEFAULT_TENANT_CODE
    tenant = Tenant(
        id=DEFAULT_TENANT_ID if is_default else uuid.uuid4(),
        code=code,
        name=name,
        status="active",
        plan="enterprise" if is_default else "standard",
        is_default=is_default,
        quota_json={},
        settings_json={},
    )
    session.add(tenant)
    await session.flush()
    return tenant


async def _ensure_role(
    session: AsyncSession, name: str, description: str, scope: str = "tenant"
) -> Role:
    existing = (await session.execute(select(Role).where(Role.name == name))).scalar_one_or_none()
    if existing is not None:
        if not existing.description:
            existing.description = description
        existing.scope = scope
        return existing
    role = Role(name=name, description=description, scope=scope, is_system=True)
    session.add(role)
    await session.flush()
    return role


async def _ensure_user(
    session: AsyncSession,
    spec: DemoUserSpec,
    *,
    tenant_id: uuid.UUID,
    password: str,
    role_map: dict[str, Role],
    reset_existing_passwords: bool,
) -> tuple[User, str]:
    existing = (
        await session.execute(select(User).where(User.username == spec.username))
    ).scalar_one_or_none()
    if existing is None:
        user = User(
            tenant_id=tenant_id,
            username=spec.username,
            email=spec.email,
            display_name=spec.display_name,
            password_hash=hash_password(password),
            is_active=True,
            attributes_json=dict(spec.attributes),
        )
        session.add(user)
        await session.flush()
        status = "created"
    else:
        user = existing
        user.display_name = spec.display_name
        user.is_active = True
        # Merge for bootstrap admin so existing metadata (e.g. is_bootstrap_admin) stays intact
        if spec.preserve_existing_password:
            merged = dict(user.attributes_json or {})
            merged.update(spec.attributes)
            user.attributes_json = merged
            if os.environ.get("SEED_RESET_ADMIN_PASSWORD") == "1":
                user.password_hash = hash_password(password)
        else:
            user.attributes_json = dict(spec.attributes)
            if reset_existing_passwords:
                user.password_hash = hash_password(password)
        status = "updated"

    desired_role_ids = {role_map[r].id for r in spec.roles if r in role_map}
    existing_links = list(
        (await session.execute(select(UserRole).where(UserRole.user_id == user.id))).scalars().all()
    )
    existing_role_ids = {lnk.role_id for lnk in existing_links}
    for rid in desired_role_ids - existing_role_ids:
        session.add(UserRole(user_id=user.id, role_id=rid))
    if not spec.preserve_existing_password:
        for lnk in existing_links:
            if lnk.role_id not in desired_role_ids:
                await session.delete(lnk)
    await session.flush()
    return user, status


async def _ensure_domain_perm(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    domain_id: uuid.UUID,
    subject_type: str,
    subject_id: uuid.UUID,
    permission: str,
) -> str:
    existing = (
        await session.execute(
            select(DomainPermission).where(
                DomainPermission.tenant_id == tenant_id,
                DomainPermission.domain_id == domain_id,
                DomainPermission.subject_type == subject_type,
                DomainPermission.subject_id == subject_id,
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        session.add(
            DomainPermission(
                tenant_id=tenant_id,
                domain_id=domain_id,
                subject_type=subject_type,
                subject_id=subject_id,
                permission=permission,
                is_active=True,
            )
        )
        await session.flush()
        return "created"
    existing.permission = permission
    existing.is_active = True
    await session.flush()
    return "updated"


async def _ensure_rls_policy(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    dataset_id: uuid.UUID,
    name: str,
    description: str,
    predicate_json: dict[str, Any],
    priority: int = 10,
) -> str:
    existing = (
        await session.execute(
            select(RLSPolicy).where(
                RLSPolicy.tenant_id == tenant_id,
                RLSPolicy.dataset_id == dataset_id,
                RLSPolicy.name == name,
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        session.add(
            RLSPolicy(
                tenant_id=tenant_id,
                dataset_id=dataset_id,
                name=name,
                description=description,
                subject_type="all",
                subject_id=None,
                predicate_json=predicate_json,
                priority=priority,
                is_active=True,
            )
        )
        await session.flush()
        return "created"
    existing.description = description
    existing.subject_type = "all"
    existing.subject_id = None
    existing.predicate_json = predicate_json
    existing.priority = priority
    existing.is_active = True
    await session.flush()
    return "updated"


async def _ensure_cls_policy(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    dataset_id: uuid.UUID,
    column_name: str,
    subject_type: str,
    subject_id: uuid.UUID | None,
    action: str,
    mask_config_json: dict[str, Any] | None = None,
) -> str:
    stmt = select(CLSPolicy).where(
        CLSPolicy.tenant_id == tenant_id,
        CLSPolicy.dataset_id == dataset_id,
        CLSPolicy.column_name == column_name,
        CLSPolicy.subject_type == subject_type,
    )
    if subject_id is None:
        stmt = stmt.where(CLSPolicy.subject_id.is_(None))
    else:
        stmt = stmt.where(CLSPolicy.subject_id == subject_id)
    existing = (await session.execute(stmt)).scalars().first()
    cfg = mask_config_json if action == "mask_partial" else {}
    if existing is None:
        session.add(
            CLSPolicy(
                tenant_id=tenant_id,
                dataset_id=dataset_id,
                column_name=column_name,
                subject_type=subject_type,
                subject_id=subject_id,
                action=action,
                mask_config_json=cfg or {},
                is_active=True,
            )
        )
        await session.flush()
        return "created"
    existing.action = action
    existing.mask_config_json = cfg or {}
    existing.is_active = True
    await session.flush()
    return "updated"


async def _detect_real_regions(
    session: AsyncSession,
    settings: Settings,
    sales_ds: Dataset | None,
) -> tuple[list[str], str, str]:
    """Read distinct region values from live PG16 sales table when reachable."""
    default_east = "华东"
    default_south = "华南"
    if sales_ds is None:
        return [], default_east, default_south
    source = await session.get(DataSource, sales_ds.datasource_id)
    if source is None or not source.is_active or source.last_test_status != "ok_readonly":
        return [], default_east, default_south
    try:
        ds_service = DatasourceService(DatasourceRepository(session), settings)
        connector = ds_service.build_connector_for(source)
        table_ref = (
            f'"{sales_ds.source_schema}"."{sales_ds.source_table}"'
            if sales_ds.source_schema
            else f'"{sales_ds.source_table}"'
        )
        qres = await connector.execute_sync(
            f"SELECT DISTINCT region FROM {table_ref} ORDER BY region LIMIT 50",  # noqa: S608
            timeout_seconds=10,
            max_rows=50,
        )
        regions = [str(r[0]) for r in qres.rows if r and r[0] is not None]
    except Exception as exc:
        logger.warning("Could not inspect live regions (%s); using defaults", type(exc).__name__)
        return [], default_east, default_south

    east = next(
        (r for r in regions if "华东" in r or r.lower() in {"east", "east_cn"}),
        default_east,
    )
    south = next(
        (r for r in regions if "华南" in r or r.lower() in {"south", "south_cn"}),
        default_south,
    )
    return regions, east, south


async def seed_rbac_demo(
    session: AsyncSession,
    settings: Settings,
    *,
    tenant_code: str = DEFAULT_TENANT_CODE,
    demo_password: str | None = None,
    reset_existing_passwords: bool = False,
) -> dict[str, Any]:
    """Idempotently initialize RBAC roles, 4 contrast demo accounts, and RLS/CLS policies."""
    resolved_password = (
        demo_password
        or os.environ.get(_DEMO_PASSWORD_ENV)
        or ("" if settings.app_env in {"staging", "production"} else _LOCAL_DEFAULT_DEV_PASS)
    )
    if not resolved_password or len(resolved_password) < 8:
        raise RuntimeError(f"{_DEMO_PASSWORD_ENV} (min 8 chars) is required in {settings.app_env}")

    tenant = await _ensure_tenant(session, code=tenant_code)

    role_map: dict[str, Role] = {}
    for rname, rdesc, rscope in SYSTEM_ROLES:
        role_map[rname] = await _ensure_role(session, rname, rdesc, rscope)

    sales_ds = (
        await session.execute(
            select(Dataset).where(
                Dataset.tenant_id == tenant.id, Dataset.code == "dws_sales_orders"
            )
        )
    ).scalar_one_or_none()
    omni_ds = (
        await session.execute(
            select(Dataset).where(
                Dataset.tenant_id == tenant.id, Dataset.code == "dws_omni_retail_orders"
            )
        )
    ).scalar_one_or_none()

    detected_regions, east_val, south_val = await _detect_real_regions(session, settings, sales_ds)

    user_specs = [
        DemoUserSpec(
            username="admin",
            email="admin@chatbi.local",
            display_name="平台管理员",
            roles=("admin", "developer"),
            attributes={"department": "数据平台部", "title": "总部管理员"},
            preserve_existing_password=True,
        ),
        DemoUserSpec(
            username="sales_east",
            email="sales_east@chatbi.local",
            display_name="华东销售经理",
            roles=("analyst",),
            attributes={"region": [east_val], "dept": "sales", "title": "华东销售经理"},
        ),
        DemoUserSpec(
            username="analyst_south",
            email="analyst_south@chatbi.local",
            display_name="华南分析师",
            roles=("analyst",),
            attributes={"region": [south_val], "dept": "analytics", "title": "华南分析师"},
        ),
        DemoUserSpec(
            username="viewer_finance",
            email="viewer_finance@chatbi.local",
            display_name="财务查看员",
            roles=("viewer",),
            # Deliberately omits `region` to demonstrate RLS fail-closed (1=0) + CLS deny.
            attributes={"dept": "finance", "title": "财务查看员"},
        ),
    ]

    users_summary: list[dict[str, Any]] = []
    for spec in user_specs:
        user, status = await _ensure_user(
            session,
            spec,
            tenant_id=tenant.id,
            password=resolved_password,
            role_map=role_map,
            reset_existing_passwords=reset_existing_passwords,
        )
        users_summary.append(
            {
                "username": user.username,
                "email": user.email,
                "display_name": user.display_name,
                "roles": list(spec.roles),
                "attributes_json": dict(user.attributes_json or {}),
                "status": status,
            }
        )

    # Domain permissions
    domain_perms_summary: list[dict[str, Any]] = []
    sales_domain = (
        await session.execute(
            select(Domain).where(Domain.tenant_id == tenant.id, Domain.code == "sales")
        )
    ).scalar_one_or_none()
    omni_domain = (
        await session.execute(
            select(Domain).where(Domain.tenant_id == tenant.id, Domain.code == "omni_retail")
        )
    ).scalar_one_or_none()

    if sales_domain is not None:
        for role_name, perm_level in (("analyst", "read"), ("viewer", "read")):
            st = await _ensure_domain_perm(
                session,
                tenant_id=tenant.id,
                domain_id=sales_domain.id,
                subject_type="role",
                subject_id=role_map[role_name].id,
                permission=perm_level,
            )
            domain_perms_summary.append(
                {"domain": "sales", "role": role_name, "permission": perm_level, "status": st}
            )
    if omni_domain is not None:
        st = await _ensure_domain_perm(
            session,
            tenant_id=tenant.id,
            domain_id=omni_domain.id,
            subject_type="role",
            subject_id=role_map["analyst"].id,
            permission="read",
        )
        domain_perms_summary.append(
            {"domain": "omni_retail", "role": "analyst", "permission": "read", "status": st}
        )

    # RLS & CLS policies on dws_sales_orders (and RLS on dws_omni_retail_orders if present)
    rls_summary: list[dict[str, Any]] = []
    cls_summary: list[dict[str, Any]] = []
    deactivated_legacy_cls = 0

    if sales_ds is not None:
        st = await _ensure_rls_policy(
            session,
            tenant_id=tenant.id,
            dataset_id=sales_ds.id,
            name=RLS_SALES_NAME,
            description=(
                "非管理员按用户 attributes_json.region 强制注入大区过滤；"
                "缺失该属性时 fail-closed 返回 1=0（0 行）。"
            ),
            predicate_json={
                "column": "region",
                "op": "in",
                "attr_key": "region",
                "bypass_roles": ["admin"],
            },
            priority=10,
        )
        rls_summary.append({"dataset": sales_ds.code, "name": RLS_SALES_NAME, "status": st})

        # Deactivate any legacy subject_type='all' mask_partial policy on customer_phone
        # so admin sees plaintext while analyst sees mask_partial and viewer gets deny.
        legacy_all_cls = list(
            (
                await session.execute(
                    select(CLSPolicy).where(
                        CLSPolicy.tenant_id == tenant.id,
                        CLSPolicy.dataset_id == sales_ds.id,
                        CLSPolicy.column_name == "customer_phone",
                        CLSPolicy.subject_type == "all",
                        CLSPolicy.is_active.is_(True),
                    )
                )
            )
            .scalars()
            .all()
        )
        for row in legacy_all_cls:
            row.is_active = False
            deactivated_legacy_cls += 1

        for role_name, action, cfg in (
            ("analyst", "mask_partial", {"prefix": 3, "suffix": 4, "mask": "****"}),
            ("data_steward", "mask_partial", {"prefix": 3, "suffix": 4, "mask": "****"}),
            ("viewer", "deny", {}),
        ):
            st = await _ensure_cls_policy(
                session,
                tenant_id=tenant.id,
                dataset_id=sales_ds.id,
                column_name="customer_phone",
                subject_type="role",
                subject_id=role_map[role_name].id,
                action=action,
                mask_config_json=cfg,
            )
            cls_summary.append(
                {
                    "dataset": sales_ds.code,
                    "column": "customer_phone",
                    "role": role_name,
                    "action": action,
                    "status": st,
                }
            )

    if omni_ds is not None:
        st = await _ensure_rls_policy(
            session,
            tenant_id=tenant.id,
            dataset_id=omni_ds.id,
            name=RLS_OMNI_NAME,
            description="全渠道零售订单按大区行级隔离（admin 豁免，缺属性 fail-closed）。",
            predicate_json={
                "column": "region",
                "op": "in",
                "attr_key": "region",
                "bypass_roles": ["admin"],
            },
            priority=10,
        )
        rls_summary.append({"dataset": omni_ds.code, "name": RLS_OMNI_NAME, "status": st})

    await session.commit()
    return {
        "detected_regions": detected_regions,
        "east_region": east_val,
        "south_region": south_val,
        "roles": sorted(role_map.keys()),
        "users": users_summary,
        "domain_permissions": domain_perms_summary,
        "rls_policies": rls_summary,
        "cls_policies": cls_summary,
        "deactivated_legacy_all_cls": deactivated_legacy_cls,
    }


async def _cli_main() -> None:
    settings = get_settings()
    init_db(settings)
    try:
        async with get_session_factory()() as session:
            summary = await seed_rbac_demo(
                session,
                settings,
                reset_existing_passwords=os.environ.get("SEED_RESET_DEMO_PASSWORDS") == "1",
            )
            print(json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        await dispose_db()


if __name__ == "__main__":
    asyncio.run(_cli_main())
