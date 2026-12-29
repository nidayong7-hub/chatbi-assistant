"""Idempotent simplified RBAC demo seed.

Seeds:
- Platform role ``super_admin`` (dedicated to tenant lifecycle management)
- Tenant built-in roles: ``viewer``, ``analyst``, ``admin``
- 2 example business roles in ``access_state.config``:
  - ``华东销售`` (tier=viewer, can_export=True, region-filtered sales dataset, masked phone)
  - ``财务查看`` (tier=viewer, can_export=False, region-filtered sales dataset, denied phone)
- 4 contrast accounts:
  - ``admin`` (role: ``admin`` — sees all tenant datasets, raw browse, unmodeled query, audited)
  - ``sales_east`` (role: ``华东销售``, attribute ``region=["华东"]``)
  - ``analyst_south`` (role: ``analyst``, attribute ``region=["华南"]``)
  - ``viewer_finance`` (role: ``财务查看``, deliberately missing ``region`` -> fail-closed 0 rows)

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
    AttributeFilter,
    Config,
    Membership,
    Policy,
    RoleDef,
)

logger = logging.getLogger("app.scripts.seed_rbac_demo")

_DEMO_PASSWORD_ENV = "DEMO_RBAC_PASSWORD"  # noqa: S105
_LOCAL_DEFAULT_DEV_PASS = "ChatBI!Demo2026"  # noqa: S105

BUILTIN_TENANT_ROLES: tuple[tuple[str, str], ...] = (
    ("viewer", "业务用户（问数、看板、已授权数据集浏览、上传文件、本人链路摘要）"),
    ("analyst", "分析师（含业务用户全部能力 + 语义层读写与编辑 + 研发链路追踪）"),
    ("admin", "企业管理员（本租户全部功能 + 原始表浏览 + 未建模问数）"),
)


@dataclass(frozen=True, slots=True)
class DemoUserSpec:
    username: str
    email: str
    display_name: str
    roles: tuple[str, ...]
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
        await session.execute(
            select(Role).where(Role.tenant_id == tenant_id, Role.name == name)
        )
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
    for rname in spec.roles:
        session.add(UserRole(user_id=user.id, role_id=role_map[rname].id))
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
    """Idempotently initialize simplified roles, attributes, policies, and demo users."""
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
    for rname, rdesc in (
        ("华东销售", "示例业务角色：业务用户档 + 允许导出 + 大区属性过滤"),
        ("财务查看", "示例业务角色：业务用户档 + 禁止导出 + 大区属性过滤 + 手机号隐藏"),
    ):
        role_map[rname] = await _ensure_role(
            session,
            tenant_id=tenant.id,
            name=rname,
            description=rdesc,
            scope="tenant",
            is_system=False,
        )

    user_specs = [
        DemoUserSpec(
            username="admin",
            email="admin@chatbi.local",
            display_name="企业管理员",
            roles=("admin",),
            properties={"dept": ["数据平台部"]},
            preserve_existing_password=True,
        ),
        DemoUserSpec(
            username="sales_east",
            email="sales_east@chatbi.local",
            display_name="华东销售经理",
            roles=("华东销售",),
            properties={"region": ["华东"], "dept": ["销售部"]},
        ),
        DemoUserSpec(
            username="analyst_south",
            email="analyst_south@chatbi.local",
            display_name="华南分析师",
            roles=("analyst",),
            properties={"region": ["华南"], "dept": ["分析部"]},
        ),
        DemoUserSpec(
            username="viewer_finance",
            email="viewer_finance@chatbi.local",
            display_name="财务查看员",
            roles=("财务查看",),
            # Deliberately omits `region` to demonstrate fail-closed 0 rows.
            properties={"dept": ["财务部"]},
        ),
    ]

    users_summary: list[dict[str, Any]] = []
    member_entries: dict[str, Membership] = {}
    for spec in user_specs:
        user, status = await _ensure_user(
            session,
            spec,
            tenant_id=tenant.id,
            password=resolved_password,
            role_map=role_map,
            reset_existing_passwords=reset_existing_passwords,
        )
        member_entries[str(user.id)] = Membership(values=dict(spec.properties))
        users_summary.append(
            {
                "username": user.username,
                "status": status,
                "roles": list(spec.roles),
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
    policies: list[Policy] = []
    if sales_ds is not None:
        ds_cols = fields(sales_ds)
        region_col = next((c for c in ds_cols if "region" in c.lower()), None)
        phone_col = next((c for c in ds_cols if "phone" in c.lower()), None)

        def _col_map(phone_level: str) -> dict[str, str]:
            return {
                c: (phone_level if c == phone_col else "allow")
                for c in ds_cols
            }

        row_filters = (
            [AttributeFilter(column=region_col, attribute="region")] if region_col else []
        )
        row_mode = "by_attributes" if row_filters else "all_rows"
        policies.extend(
            [
                Policy(
                    role="华东销售",
                    dataset=sales_ds.id,
                    mode=row_mode,
                    filters=row_filters,
                    columns=_col_map("mask_partial"),  # type: ignore[arg-type]
                ),
                Policy(
                    role="财务查看",
                    dataset=sales_ds.id,
                    mode=row_mode,
                    filters=row_filters,
                    columns=_col_map("deny"),  # type: ignore[arg-type]
                ),
                Policy(
                    role="analyst",
                    dataset=sales_ds.id,
                    mode="all_rows",
                    filters=[],
                    columns=_col_map("mask_partial"),  # type: ignore[arg-type]
                ),
                Policy(
                    role="admin",
                    dataset=sales_ds.id,
                    mode="all_rows",
                    filters=[],
                    columns=_col_map("mask_partial"),  # type: ignore[arg-type]
                ),
            ]
        )

    dataset_classified: dict[str, list[str]] = {}
    if sales_ds is not None:
        dataset_classified[str(sales_ds.id)] = sorted(fields(sales_ds))
    cfg = Config(
        attributes={
            "region": Attribute(name="region", options=["华东", "华南", "华北", "西南"]),
            "dept": Attribute(name="dept", options=["销售部", "分析部", "财务部", "数据平台部"]),
        },
        members=member_entries,
        role_defs={
            "华东销售": RoleDef(tier="viewer", can_export=True),
            "财务查看": RoleDef(tier="viewer", can_export=False),
        },
        policies=policies,
        dataset_classified=dataset_classified,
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
            target=f"{len(users_summary)} 个账号 · {len(policies)} 条数据集授权",
        )
    )
    await session.commit()
    return {
        "tenant": tenant.code,
        "users": users_summary,
        "policies_count": len(policies),
        "revision": state.revision,
    }


async def _main() -> None:
    settings = get_settings()
    init_db(settings)
    factory = get_session_factory()
    async with factory() as session:
        summary = await seed_rbac_demo(
            session,
            settings,
            reset_existing_passwords=os.environ.get("SEED_RESET_ADMIN_PASSWORD") == "1",
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    await dispose_db()


if __name__ == "__main__":
    asyncio.run(_main())
