"""Comprehensive tests for simplified access control, multi-role merge, schema drift,
tenant role isolation, single-tenant auto-hide, super_admin boundaries, and Alembic 0013."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from app.core.security import hash_password
from app.db.models import (
    DEFAULT_TENANT_ID,
    AccessState,
    Dataset,
    DataSource,
    Domain,
    Role,
    User,
    UserRole,
)
from app.modules.access.engine import (
    build_context,
    decision,
    merged_capabilities,
    restricted_columns_by_dataset,
    rules_for,
    sync_member_attributes,
)
from app.modules.access.models import (
    Attribute,
    AttributeFilter,
    Config,
    Membership,
    Policy,
    RoleDef,
)
from app.modules.access.preview import simulate
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.query_guard.guardrail import SqlGlotQueryGuardrail
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def _login(client: AsyncClient, username: str, password: str) -> tuple[str, dict[str, Any]]:
    resp = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return str(body["access_token"]), body


def _make_dataset(columns: list[str], *, tenant_id: uuid.UUID = DEFAULT_TENANT_ID) -> Dataset:
    return Dataset(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        domain_id=uuid.uuid4(),
        datasource_id=uuid.uuid4(),
        code="orders",
        name="Orders",
        source_schema="public",
        source_table="orders",
        columns_json=[{"name": c, "type": "VARCHAR"} for c in columns],
    )


def test_multi_role_merge_tiers_export_rows_and_strictest_cls() -> None:
    ds = _make_dataset(["region", "dept", "amount", "phone", "secret"])
    cfg = Config(
        attributes={
            "region": Attribute(name="region", options=["华东", "华南", "华北"]),
            "dept": Attribute(name="dept", options=["销售", "财务"]),
        },
        role_defs={
            "role_east": RoleDef(tier="viewer", can_export=False),
            "role_south": RoleDef(tier="analyst", can_export=True),
            "role_missing": RoleDef(tier="viewer", can_export=False),
        },
        policies=[
            Policy(
                role="role_east",
                dataset=ds.id,
                mode="by_attributes",
                filters=[AttributeFilter(column="region", attribute="region")],
                columns={
                    "region": "allow",
                    "dept": "allow",
                    "amount": "allow",
                    "phone": "mask_partial",
                    "secret": "allow",
                },
            ),
            Policy(
                role="role_south",
                dataset=ds.id,
                mode="by_attributes",
                filters=[
                    AttributeFilter(column="region", attribute="region"),
                    AttributeFilter(column="dept", attribute="dept"),
                ],
                columns={
                    "region": "allow",
                    "dept": "allow",
                    "amount": "allow",
                    "phone": "deny",
                    "secret": "mask_partial",
                },
            ),
            Policy(
                role="role_missing",
                dataset=ds.id,
                mode="by_attributes",
                filters=[AttributeFilter(column="dept", attribute="dept")],
                columns={"region": "allow", "dept": "allow", "amount": "allow"},
            ),
        ],
    )

    # 1. Tier takes highest (analyst > viewer), export takes OR (True).
    tier, can_export, caps = merged_capabilities(cfg, ["role_east", "role_south"])
    assert tier == "analyst"
    assert can_export is True
    assert "semantic:manage" in caps
    assert "trace:view_dev" in caps
    assert "results:export" in caps
    assert "governance:manage" not in caps
    assert "explorer:browse_raw" not in caps
    assert "chat:unmodeled_query" not in caps

    # 2. Both role_east (has region) and role_missing (missing dept) -> union keeps role_east!
    res_partial = decision(
        ds,
        cfg,
        Membership(values={"region": ["华东"]}),
        ["role_east", "role_missing"],
        has_admin_tier=False,
    )
    assert res_partial["row_mode"] == "filtered"
    assert len(res_partial["groups"]) == 1
    assert res_partial["groups"][0] == [
        {"column": "region", "attribute": "region", "values": ["华东"]}
    ]
    # Unclassified columns in role_missing default to deny -> strictest wins!
    assert res_partial["columns"]["phone"] == "deny"
    assert res_partial["columns"]["secret"] == "deny"
    assert res_partial["columns"]["amount"] == "allow"

    # 3. ALL granting roles missing required attribute -> fail-closed empty scope (1 = 0).
    res_empty = decision(
        ds,
        cfg,
        Membership(values={}),
        ["role_east", "role_missing"],
        has_admin_tier=False,
    )
    assert res_empty["row_mode"] == "empty"
    assert set(res_empty["missing_attrs"]) == {"region", "dept"}
    rls, _cls = rules_for(res_empty)
    assert len(rls) == 1 and rls[0].scope == {"mode": "empty", "groups": []}

    # 4. Strictest CLS merge: role_east (mask_partial phone, allow secret)
    #    + role_south (deny phone, mask_partial secret) -> deny phone, mask_partial secret.
    res_both = decision(
        ds,
        cfg,
        Membership(values={"region": ["华东", "华南"], "dept": ["销售"]}),
        ["role_east", "role_south"],
        has_admin_tier=False,
    )
    assert res_both["columns"]["phone"] == "deny"
    assert res_both["columns"]["secret"] == "mask_partial"
    assert res_both["columns"]["amount"] == "allow"


def test_schema_drift_keeps_old_columns_and_denies_new_column() -> None:
    ds = _make_dataset(["region", "amount", "phone", "new_margin"])
    cfg = Config(
        attributes={"region": Attribute(name="region", options=["华东"])},
        policies=[
            Policy(
                role="viewer",
                dataset=ds.id,
                mode="by_attributes",
                filters=[AttributeFilter(column="region", attribute="region")],
                # Only old columns configured; `new_margin` appeared after schema drift.
                columns={"region": "allow", "amount": "allow", "phone": "mask_partial"},
            )
        ],
    )
    res = decision(
        ds,
        cfg,
        Membership(values={"region": ["华东"]}),
        ["viewer"],
        has_admin_tier=False,
    )
    # Must NOT fail with stale binding error.
    assert "reason" not in res
    assert res["columns"]["region"] == "allow"
    assert res["columns"]["amount"] == "allow"
    assert res["columns"]["phone"] == "mask_partial"
    assert res["columns"]["new_margin"] == "deny"
    assert res["unclassified_columns"] == ["new_margin"]


def test_synthetic_preview_executes_guardrail_filtered_and_empty() -> None:
    ds = _make_dataset(["region", "amount", "phone"])
    source = DataSource(
        id=ds.datasource_id,
        tenant_id=DEFAULT_TENANT_ID,
        name="demo",
        engine_type="duckdb",
        connection_meta_json={},
        credentials_encrypted="x",
        encryption_key_version=1,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
        max_rows=100,
    )
    domain = Domain(id=ds.domain_id, tenant_id=DEFAULT_TENANT_ID, code="sales", name="Sales")
    cfg = Config(
        attributes={"region": Attribute(name="region", options=["华东", "华南"])},
        policies=[
            Policy(
                role="viewer",
                dataset=ds.id,
                mode="by_attributes",
                filters=[AttributeFilter(column="region", attribute="region")],
                columns={"region": "allow", "amount": "allow", "phone": "mask_partial"},
            )
        ],
    )
    # Valid attribute -> sees only matching synthetic row, phone masked.
    scope_ok = decision(
        ds, cfg, Membership(values={"region": ["华东"]}), ["viewer"], has_admin_tier=False
    )
    rls, cls = rules_for(scope_ok)
    ctx_ok = UserSecurityContext(
        user_id=uuid.uuid4(),
        username="u1",
        email="u1@example.com",
        roles=["viewer"],
        scopes={ds.id: scope_ok},
    )
    bundle_ok = ResolvedDatasetBundle(
        domain=domain,
        dataset=ds,
        datasource=source,
        dialect="duckdb",
        rls_rules=rls,
        cls_rules=cls,
        mapped=True,
    )
    out = simulate(ctx_ok, bundle_ok)
    assert out["columns"] == ["region", "amount", "phone"]
    ok_rows = [r for r in out["rows"] if r["state"] == "ok"]
    assert len(ok_rows) == 1
    assert ok_rows[0]["values"][0] == "华东"
    assert "*" in str(ok_rows[0]["values"][2])

    # Missing attribute -> fail-closed 1=0 -> 0 rows returned!
    scope_empty = decision(ds, cfg, Membership(values={}), ["viewer"], has_admin_tier=False)
    rls_e, cls_e = rules_for(scope_empty)
    bundle_empty = ResolvedDatasetBundle(
        domain=domain,
        dataset=ds,
        datasource=source,
        dialect="duckdb",
        rls_rules=rls_e,
        cls_rules=cls_e,
        mapped=True,
    )
    ctx_empty = ctx_ok.model_copy(update={"scopes": {ds.id: scope_empty}})
    guarded = SqlGlotQueryGuardrail().validate_and_rewrite(
        'SELECT "region", "amount" FROM "public"."orders"',
        user_ctx=ctx_empty,
        dataset_cfg=bundle_empty.build_guard_config(),
    )
    assert "1 = 0" in guarded.guarded_sql


async def test_admin_default_all_datasets_with_cls_and_audit(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    dom_id = seeded_users["viewer"]["domain_id"]
    src = DataSource(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        name="dw",
        engine_type="postgres",
        connection_meta_json={"host": "10.0.0.1"},
        credentials_encrypted="x",
        encryption_key_version=1,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    ds = Dataset(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom_id,
        datasource_id=src.id,
        code="sales_orders",
        name="Sales Orders",
        source_schema="public",
        source_table="sales_orders",
        columns_json=[
            {"name": "region", "type": "VARCHAR"},
            {"name": "amount", "type": "NUMERIC"},
            {"name": "customer_phone", "type": "VARCHAR"},
        ],
    )
    db_session.add_all([src, ds])
    await db_session.commit()

    token, login_body = await _login(client, "admin", "AdminPass!2026")
    user = login_body["user"]
    assert user["tier"] == "admin"
    assert user["can_export"] is True
    assert user["multi_tenant_enabled"] is False
    assert user["tenant_count"] == 1
    for op in (
        "governance:manage",
        "datasources:manage",
        "semantic:manage",
        "semantic:read",
        "trace:view_dev",
        "trace:read",
        "explorer:browse_raw",
        "chat:unmodeled_query",
        "results:export",
    ):
        assert op in user["capabilities"], f"missing {op}"
    assert str(dom_id) in user["allowed_domain_ids"]

    # Create a second admin to configure CLS masking on `admin` (respects SELF_CHANGE guard).
    admin_role = await db_session.scalar(
        select(Role).where(Role.tenant_id == DEFAULT_TENANT_ID, Role.name == "admin")
    )
    admin2 = User(
        tenant_id=DEFAULT_TENANT_ID,
        username="admin2",
        email="admin2@example.com",
        display_name="Second Admin",
        password_hash=hash_password("Admin2Pass!2026"),
        is_active=True,
    )
    db_session.add(admin2)
    await db_session.flush()
    db_session.add(UserRole(user_id=admin2.id, role_id=admin_role.id))
    await db_session.commit()

    # Configure CLS masking on `admin` role via AccessState (must NOT be bypassed!).
    headers = {"Authorization": f"Bearer {token}"}
    state = await db_session.get(AccessState, DEFAULT_TENANT_ID)
    cfg = Config.model_validate(state.config or {})
    cfg.policies.append(
        Policy(
            role="admin",
            dataset=ds.id,
            mode="all_rows",
            filters=[],
            columns={
                "region": "allow",
                "amount": "allow",
                "customer_phone": "mask_partial",
            },
        )
    )
    state.config = cfg.model_dump(mode="json")
    state.revision += 1
    await db_session.commit()

    # SELF_CHANGE guard forbids admin from altering policies on their own role via HTTP.
    snap = (await client.get("/api/v1/access", headers=headers)).json()
    self_put = await client.put(
        "/api/v1/access",
        headers=headers,
        json={
            "revision": snap["revision"],
            "policy": {
                "role": "admin",
                "dataset": str(ds.id),
                "mode": "all_rows",
                "filters": [],
                "columns": {"region": "allow", "amount": "allow", "customer_phone": "allow"},
            },
        },
    )
    assert self_put.status_code == 403
    assert self_put.json()["code"] == "SELF_CHANGE"

    # Re-login? No need — policy applies immediately on next request!
    # Verify restricted_columns_by_dataset picks up `customer_phone`.
    restricted = await restricted_columns_by_dataset(db_session, tenant_id=DEFAULT_TENANT_ID)
    assert restricted[ds.id] == {"customer_phone"}

    # Verify admin's /auth/me/permissions shows `customer_phone` masked.
    perms = (await client.get("/api/v1/auth/me/permissions", headers=headers)).json()
    ds_summary = perms["domains"][0]["datasets"][0]
    assert ds_summary["row_scope_status"] == "unrestricted"
    assert any(
        c["column_name"] == "customer_phone" and c["action"] == "mask_partial"
        for c in ds_summary["masked_columns"]
    )

    # Verify schema drift via Access snapshot: adding column marks it unclassified.
    ds.columns_json = [*ds.columns_json, {"name": "vip_score", "type": "INT"}]
    await db_session.commit()
    snap2 = (await client.get("/api/v1/access", headers=headers)).json()
    pol = next(p for p in snap2["policies"] if p["role"] == "admin")
    assert pol["unclassified_columns"] == ["vip_score"]

    # Sync member attributes hook (OIDC-ready).
    attr_res = await client.put(
        "/api/v1/access",
        headers=headers,
        json={
            "revision": snap2["revision"],
            "attribute": {"name": "region", "options": ["华东", "华南"]},
        },
    )
    assert attr_res.status_code == 200
    viewer_id = seeded_users["viewer"]["id"]
    await sync_member_attributes(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        user_id=viewer_id,
        values={"region": ["华东", "华南", "非法值"]},
    )
    await db_session.commit()
    viewer_obj = await db_session.get(User, viewer_id)
    v_ctx = await build_context(db_session, viewer_obj, ["viewer"])
    assert v_ctx.properties == {"region": ["华东", "华南"]}


async def test_same_name_roles_isolated_across_tenants_and_single_tenant_flag(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    sa_role = Role(
        tenant_id=DEFAULT_TENANT_ID,
        name="super_admin",
        scope="platform",
        is_system=True,
    )
    db_session.add(sa_role)
    await db_session.flush()
    sa_user = User(
        tenant_id=DEFAULT_TENANT_ID,
        username="platform_sa",
        email="sa@platform.local",
        display_name="Platform SA",
        password_hash=hash_password("SuperPass!2026"),
        is_active=True,
    )
    db_session.add(sa_user)
    await db_session.flush()
    db_session.add(UserRole(user_id=sa_user.id, role_id=sa_role.id))
    await db_session.commit()

    # Single tenant -> multi_tenant_enabled=False, super_admin has ONLY platform:manage_tenants.
    sa_tok, sa_body = await _login(client, "platform_sa", "SuperPass!2026")
    assert sa_body["user"]["multi_tenant_enabled"] is False
    assert sa_body["user"]["tenant_count"] == 1
    assert sa_body["user"]["capabilities"] == ["platform:manage_tenants"]

    # Create 2nd tenant -> multi_tenant_enabled flips to True.
    create_t = await client.post(
        "/api/v1/platform/tenants",
        headers={"Authorization": f"Bearer {sa_tok}"},
        json={
            "code": "tenant_b",
            "name": "租户 B",
            "initial_admin": {
                "username": "b_admin",
                "email": "b_admin@tenantb.local",
                "display_name": "B Admin",
                "password": "TenantB!2026",
            },
        },
    )
    assert create_t.status_code == 201, create_t.text

    a_tok, a_body = await _login(client, "admin", "AdminPass!2026")
    b_tok, b_body = await _login(client, "b_admin", "TenantB!2026")
    assert a_body["user"]["multi_tenant_enabled"] is True
    assert a_body["user"]["tenant_count"] == 2
    assert b_body["user"]["multi_tenant_enabled"] is True

    # Both tenants create a custom role named "华东销售" with NO conflict.
    a_snap = (
        await client.get("/api/v1/access", headers={"Authorization": f"Bearer {a_tok}"})
    ).json()
    b_snap = (
        await client.get("/api/v1/access", headers={"Authorization": f"Bearer {b_tok}"})
    ).json()

    r_a = await client.put(
        "/api/v1/access",
        headers={"Authorization": f"Bearer {a_tok}"},
        json={
            "revision": a_snap["revision"],
            "role": {"name": "华东销售", "tier": "viewer", "can_export": True},
        },
    )
    r_b = await client.put(
        "/api/v1/access",
        headers={"Authorization": f"Bearer {b_tok}"},
        json={
            "revision": b_snap["revision"],
            "role": {"name": "华东销售", "tier": "analyst", "can_export": False},
        },
    )
    assert r_a.status_code == 200, r_a.text
    assert r_b.status_code == 200, r_b.text

    a_roles = {
        r["name"]: r
        for r in (
            await client.get("/api/v1/access", headers={"Authorization": f"Bearer {a_tok}"})
        ).json()["roles"]
    }
    b_roles = {
        r["name"]: r
        for r in (
            await client.get("/api/v1/access", headers={"Authorization": f"Bearer {b_tok}"})
        ).json()["roles"]
    }
    assert a_roles["华东销售"]["tier"] == "viewer" and a_roles["华东销售"]["can_export"] is True
    assert b_roles["华东销售"]["tier"] == "analyst" and b_roles["华东销售"]["can_export"] is False


def test_alembic_0013_upgrade_and_downgrade_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import get_settings

    db_file = tmp_path / "mig0013.db"
    async_url = f"sqlite+aiosqlite:///{db_file}"
    sync_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", async_url)
    get_settings.cache_clear()

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    try:
        # Upgrade to 0012 (V1 tables & users.attributes_json exist).
        alembic_command.upgrade(cfg, "0012_multi_tenant")
        eng = sa.create_engine(sync_url)
        with eng.begin() as conn:
            insp = sa.inspect(conn)
            tables = set(insp.get_table_names())
            assert {"domain_permissions", "rls_policies", "cls_policies"} <= tables
            assert "attributes_json" in {c["name"] for c in insp.get_columns("users")}

        # Upgrade to 0013 (drops V1 tables + users.attributes_json, tenant-scopes roles).
        alembic_command.upgrade(cfg, "0013_simplify_access")
        with eng.begin() as conn:
            insp = sa.inspect(conn)
            tables = set(insp.get_table_names())
            assert not ({"domain_permissions", "rls_policies", "cls_policies"} & tables)
            assert "attributes_json" not in {c["name"] for c in insp.get_columns("users")}
            assert "tenant_id" in {c["name"] for c in insp.get_columns("roles")}
            # Two tenants can share the same role name.
            t2_id = uuid.uuid4()
            conn.execute(
                sa.text(
                    "INSERT INTO tenants "
                    "(id, code, name, status, plan, is_default, quota_json, settings_json) "
                    "VALUES (:id, 't2', 'T2', 'active', 'standard', 0, '{}', '{}')"
                ),
                {"id": t2_id.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO roles (id, tenant_id, name, description, scope, is_system) "
                    "VALUES (:id, :tid, '华东销售', '', 'tenant', 0)"
                ),
                {"id": uuid.uuid4().hex, "tid": DEFAULT_TENANT_ID.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO roles (id, tenant_id, name, description, scope, is_system) "
                    "VALUES (:id, :tid, '华东销售', '', 'tenant', 0)"
                ),
                {"id": uuid.uuid4().hex, "tid": t2_id.hex},
            )

        # Downgrade refuses while duplicate role names exist across tenants.
        with pytest.raises(RuntimeError, match="duplicate role name"):
            alembic_command.downgrade(cfg, "0012_multi_tenant")

        # Remove duplicate role, then downgrade cleanly restores V1 schema.
        with eng.begin() as conn:
            conn.execute(sa.text("DELETE FROM roles WHERE name = '华东销售'"))
        alembic_command.downgrade(cfg, "0012_multi_tenant")
        with eng.begin() as conn:
            insp = sa.inspect(conn)
            tables = set(insp.get_table_names())
            assert {"domain_permissions", "rls_policies", "cls_policies"} <= tables
            assert "attributes_json" in {c["name"] for c in insp.get_columns("users")}
            assert "tenant_id" not in {c["name"] for c in insp.get_columns("roles")}

        # Re-upgrade back to head.
        alembic_command.upgrade(cfg, "head")
        eng.dispose()
    finally:
        get_settings.cache_clear()
