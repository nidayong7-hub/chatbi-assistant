"""Idempotent V3 RBAC/DataGroup demo seed.

Seeds:
- Platform role ``super_admin`` (dedicated to tenant lifecycle management)
- Pure tenant functional identities: ``viewer``, ``analyst``, ``admin``
- 3 example data permission groups in ``access_state.config``:
  - ``sales_east_group`` (大区销售组: can_export=True, region-filtered, masked phone)
  - ``analyst_all_group`` (全量分析组: can_export=False, all_rows, masked phone)
  - ``finance_view_group`` (财务查看组: can_export=False, region-filtered, denied phone)
- 4 contrast accounts:
  - ``admin`` (identity: ``admin`` — sees all tenant datasets out-of-the-box)
  - ``sales_east`` (viewer, ``sales_east_group``, label ``region=["华东"]``)
  - ``analyst_south`` (analyst, ``analyst_all_group``, label ``region=["华南"]``)
  - ``viewer_finance`` (viewer, ``finance_view_group``, missing ``region`` -> 0 rows)

Usage (from backend/):
    DEMO_RBAC_PASSWORD='...' python -m app.scripts.seed_rbac_demo
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.db.models.access import AccessChange, AccessState
from app.db.models.auth import Role, User, UserRole
from app.db.models.semantic import Dataset
from app.db.models.tenant import DEFAULT_TENANT_CODE, DEFAULT_TENANT_ID, DEFAULT_TENANT_NAME, Tenant
from app.db.session import dispose_db, get_session_factory, init_db
from app.modules.access.engine import fields
from app.modules.access.models import (
    Attribute,
    ColumnRule,
    Config,
    DataGroup,
    DomainGrant,
    MemberBinding,
    RowCondition,
    RowRule,
)

logger = logging.getLogger("app.scripts.seed_rbac_demo")

_DEMO_PASSWORD_ENV = "DEMO_RBAC_PASSWORD"  # noqa: S105
_LOCAL_DEFAULT_DEV_PASS = "ChatBI!Demo2026"  # noqa: S105

BUILTIN_TENANT_ROLES: tuple[tuple[str, str], ...] = (
    ("viewer", "普通成员（问数、看板、已授权数据集浏览、上传文件、本人链路摘要）"),
    ("analyst", "分析师（含普通成员全部能力 + 语义层编辑 + 研发链路追踪）"),
    ("admin", "租户管理员（本租户全部功能与全量已建模数据访问）"),
)


@dataclass(frozen=True, slots=True)
class DemoUserSpec:
    username: str
    email: str
    display_name: str
    tier: str
    groups: tuple[str, ...]
    properties: dict[str, list[str]]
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
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    name: str,
    description: str,
    scope: str = "tenant",
    is_system: bool = True,
) -> Role:
    existing = (
        await session.execute(select(Role).where(Role.tenant_id == tenant_id, Role.name == name))
    ).scalar_one_or_none()
    if existing is not None:
        existing.description = description
        existing.scope = scope
        existing.is_system = is_system
        return existing
    role = Role(
        tenant_id=tenant_id,
        name=name,
        description=description,
        scope=scope,
        is_system=is_system,
    )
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
        email_owner = (
            await session.execute(select(User).where(User.email == spec.email.lower()))
        ).scalar_one_or_none()
        if email_owner is not None:
            raise RuntimeError(
                f"Refusing to seed '{spec.username}': email '{spec.email}' is already used "
                f"by user '{email_owner.username}' (tenant={email_owner.tenant_id})."
            )
        user = User(
            tenant_id=tenant_id,
            username=spec.username,
            email=spec.email,
            display_name=spec.display_name,
            password_hash=hash_password(password),
            is_active=True,
        )
        session.add(user)
        await session.flush()
        status = "created"
    else:
        if existing.tenant_id != tenant_id:
            raise RuntimeError(
                f"Refusing to migrate existing user '{spec.username}' from tenant "
                f"{existing.tenant_id} to {tenant_id}."
            )
        user = existing
        user.display_name = spec.display_name
        user.is_active = True
        if reset_existing_passwords and not spec.preserve_existing_password:
            user.password_hash = hash_password(password)
        status = "updated"

    await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
    session.add(UserRole(user_id=user.id, role_id=role_map[spec.tier].id))
    await session.flush()
    return user, status


async def seed_rbac_demo(
    session: AsyncSession,
    settings: Settings,
    *,
    tenant_code: str = DEFAULT_TENANT_CODE,
    demo_password: str | None = None,
    reset_existing_passwords: bool = False,
) -> dict[str, Any]:
    """Idempotently initialize V3 functional identities, data groups, labels, and demo users."""
    resolved_password = (
        demo_password
        or os.environ.get(_DEMO_PASSWORD_ENV)
        or ("" if settings.app_env in {"staging", "production"} else _LOCAL_DEFAULT_DEV_PASS)
    )
    if not resolved_password or len(resolved_password) < 8:
        raise RuntimeError(f"{_DEMO_PASSWORD_ENV} (min 8 chars) is required in {settings.app_env}")

    tenant = await _ensure_tenant(session, code=tenant_code)

    role_map: dict[str, Role] = {}
    await _ensure_role(
        session,
        tenant_id=DEFAULT_TENANT_ID,
        name="super_admin",
        description="平台超级管理员（专职平台租户管理）",
        scope="platform",
        is_system=True,
    )
    for rname, rdesc in BUILTIN_TENANT_ROLES:
        role_map[rname] = await _ensure_role(
            session,
            tenant_id=tenant.id,
            name=rname,
            description=rdesc,
            scope="tenant",
            is_system=True,
        )

    user_specs = [
        DemoUserSpec(
            username="admin",
            email="admin@chatbi.local",
            display_name="租户管理员",
            tier="admin",
            groups=(),
            properties={"dept": ["数据平台部"]},
            preserve_existing_password=True,
        ),
        DemoUserSpec(
            username="sales_east",
            email="sales_east@chatbi.local",
            display_name="华东销售经理",
            tier="viewer",
            groups=("sales_east_group",),
            properties={"region": ["华东"], "dept": ["销售部"]},
        ),
        DemoUserSpec(
            username="analyst_south",
            email="analyst_south@chatbi.local",
            display_name="华南分析师",
            tier="analyst",
            groups=("analyst_all_group",),
            properties={"region": ["华南"], "dept": ["分析部"]},
        ),
        DemoUserSpec(
            username="viewer_finance",
            email="viewer_finance@chatbi.local",
            display_name="财务查看员",
            tier="viewer",
            groups=("finance_view_group",),
            # Deliberately omits `region` to demonstrate fail-closed 0 rows.
            properties={"dept": ["财务部"]},
        ),
    ]

    users_summary: list[dict[str, Any]] = []
    member_entries: dict[str, MemberBinding] = {}
    for spec in user_specs:
        user, status = await _ensure_user(
            session,
            spec,
            tenant_id=tenant.id,
            password=resolved_password,
            role_map=role_map,
            reset_existing_passwords=reset_existing_passwords,
        )
        member_entries[str(user.id)] = MemberBinding(
            groups=list(spec.groups), values=dict(spec.properties)
        )
        users_summary.append(
            {
                "username": user.username,
                "status": status,
                "tier": spec.tier,
                "groups": list(spec.groups),
                "properties": dict(spec.properties),
            }
        )

    sales_ds = (
        await session.execute(
            select(Dataset).where(
                Dataset.tenant_id == tenant.id, Dataset.code == "dws_sales_orders"
            )
        )
    ).scalar_one_or_none()
    data_groups: dict[str, DataGroup] = {}
    known_columns: dict[str, list[str]] = {}
    if sales_ds is not None:
        ds_cols = fields(sales_ds)
        known_columns[str(sales_ds.id)] = sorted(ds_cols)
        region_col = next((c for c in ds_cols if "region" in c.lower()), None)
        phone_patterns = ["*phone", "*mobile", "phone"]
        region_rule = (
            RowRule(
                mode="by_attributes",
                conditions=[RowCondition(attribute="region", match_columns=[region_col])],
                when_column_absent="allow_all",
            )
            if region_col
            else RowRule(mode="all_rows")
        )
        dom_grant = [DomainGrant(domain_id=sales_ds.domain_id, include_future=True)]
        data_groups["sales_east_group"] = DataGroup(
            id="sales_east_group",
            name="大区销售组",
            description="按大区过滤行数据，允许导出，手机号部分脱敏",
            can_export=True,
            domains=dom_grant,
            row_rule=region_rule,
            column_rule=ColumnRule(sensitive_action="mask_partial", match_columns=phone_patterns),
        )
        data_groups["analyst_all_group"] = DataGroup(
            id="analyst_all_group",
            name="全量分析组",
            description="全量行可读，手机号部分脱敏",
            can_export=False,
            domains=dom_grant,
            row_rule=RowRule(mode="all_rows"),
            column_rule=ColumnRule(sensitive_action="mask_partial", match_columns=phone_patterns),
        )
        data_groups["finance_view_group"] = DataGroup(
            id="finance_view_group",
            name="财务查看组",
            description="按大区过滤行数据，禁止导出，手机号隐藏",
            can_export=False,
            domains=dom_grant,
            row_rule=region_rule,
            column_rule=ColumnRule(sensitive_action="deny", match_columns=phone_patterns),
        )

    cfg = Config(
        version=3,
        attributes={
            "region": Attribute(
                name="region", label="所属大区", options=["华东", "华南", "华北", "西南"]
            ),
            "dept": Attribute(
                name="dept",
                label="所属部门",
                options=["销售部", "分析部", "财务部", "数据平台部"],
            ),
        },
        data_groups=data_groups,
        members=member_entries,
        known_columns=known_columns,
    )
    state = await session.get(AccessState, tenant.id)
    if state is None:
        state = AccessState(
            tenant_id=tenant.id,
            revision=1,
            config=cfg.model_dump(mode="json"),
        )
        session.add(state)
    else:
        state.config = cfg.model_dump(mode="json")
        state.revision += 1
    session.add(
        AccessChange(
            tenant_id=tenant.id,
            revision=state.revision,
            actor="seed_rbac_demo",
            action="初始化种子",
            target=f"{len(users_summary)} 个成员 · {len(data_groups)} 个数据权限组",
        )
    )
    await session.commit()
    return {
        "tenant": tenant.code,
        "users": users_summary,
        "groups_count": len(data_groups),
        "revision": state.revision,
    }


async def _main() -> None:
    settings = get_settings()
    init_db(settings)
    factory = get_session_factory()
    try:
        async with factory() as session:
            result = await seed_rbac_demo(session, settings)
            print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        await dispose_db()


if __name__ == "__main__":
    asyncio.run(_main())
