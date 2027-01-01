"""Comprehensive tests for V3 access control: functional identities, data permission groups,
when_column_absent policy, sensitive glob matching, non-blocking schema drift, HTTP CRUD,
tenant isolation, single-tenant auto-hide, super_admin boundaries, and Alembic 0014."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from app.core.errors import ForbiddenError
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
    ColumnRule,
    Config,
    DataGroup,
    DatasetOverride,
    DomainGrant,
    MemberBinding,
    RowCondition,
    RowRule,
)
from app.modules.access.preview import simulate
from app.modules.chat.service import ChatService
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.query_guard.guardrail import SqlGlotQueryGuardrail
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession


async def _login(client: AsyncClient, username: str, password: str) -> tuple[str, dict[str, Any]]:
    resp = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return str(body["access_token"]), body


def _make_dataset(
    columns: list[str],
    *,
    domain_id: uuid.UUID | None = None,
    tenant_id: uuid.UUID = DEFAULT_TENANT_ID,
) -> Dataset:
    return Dataset(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        domain_id=domain_id or uuid.uuid4(),
        datasource_id=uuid.uuid4(),
        code="orders",
        name="Orders",
        source_schema="public",
        source_table="orders",
        columns_json=[{"name": c, "type": "VARCHAR"} for c in columns],
    )


def test_multi_group_merge_export_rows_and_strictest_cls() -> None:
    dom_id = uuid.uuid4()
    ds = _make_dataset(
        ["region", "dept", "amount", "phone", "address_type", "home_address", "secret"],
        domain_id=dom_id,
    )
    cfg = Config(
        attributes={
            "region": Attribute(name="region", label="大区", options=["华东", "华南", "华北"]),
            "dept": Attribute(name="dept", label="部门", options=["销售", "财务"]),
        },
        data_groups={
            "grp_east": DataGroup(
                id="grp_east",
                name="华东销售组",
                can_export=False,
                domains=[DomainGrant(domain_id=dom_id, include_future=True)],
                row_rule=RowRule(
                    mode="by_attributes",
                    conditions=[RowCondition(attribute="region", match_columns=["region"])],
                    when_column_absent="allow_all",
                ),
                column_rule=ColumnRule(
                    sensitive_action="mask_partial",
                    match_columns=["*phone", "phone", "*_address"],
                ),
            ),
            "grp_south": DataGroup(
                id="grp_south",
                name="华南导出组",
                can_export=True,
                domains=[DomainGrant(domain_id=dom_id, include_future=True)],
                row_rule=RowRule(
                    mode="by_attributes",
                    conditions=[
                        RowCondition(attribute="region", match_columns=["region"]),
                        RowCondition(attribute="dept", match_columns=["dept"]),
                    ],
                ),
                column_rule=ColumnRule(
                    sensitive_action="deny",
                    match_columns=["phone", "secret"],
                ),
            ),
            "grp_missing": DataGroup(
                id="grp_missing",
                name="缺标签测试组",
                can_export=False,
                domains=[DomainGrant(domain_id=dom_id, include_future=True)],
                row_rule=RowRule(
                    mode="by_attributes",
                    conditions=[RowCondition(attribute="dept", match_columns=["dept"])],
                ),
                column_rule=ColumnRule(sensitive_action="allow"),
            ),
        },
    )

    # 1. Single functional tier + export OR from data groups
    tier, can_export, caps = merged_capabilities(
        cfg,
        ["analyst"],
        MemberBinding(groups=["grp_east", "grp_south"]),
    )
    assert tier == "analyst"
    assert can_export is True
    assert "semantic:manage" in caps
    assert "results:export" in caps
    assert "governance:manage" not in caps
    # 2. Sensitive glob matches home_address/phone without false-positive on address_type
    res_east = decision(
        ds,
        cfg,
        MemberBinding(groups=["grp_east"], values={"region": ["华东"]}),
        ["viewer"],
        has_admin_tier=False,
    )
    assert res_east["row_mode"] == "filtered"
    assert res_east["columns"]["phone"] == "mask_partial"
    assert res_east["columns"]["home_address"] == "mask_partial"
    assert res_east["columns"]["address_type"] == "allow"
    assert res_east["columns"]["amount"] == "allow"

    # 3. Partial missing attribute across 2 groups -> union keeps valid group
    res_partial = decision(
        ds,
        cfg,
        MemberBinding(groups=["grp_east", "grp_missing"], values={"region": ["华东"]}),
        ["viewer"],
        has_admin_tier=False,
    )
    assert res_partial["row_mode"] == "filtered"
    assert len(res_partial["groups"]) == 1
    assert res_partial["groups"][0] == [
        {"column": "region", "attribute": "region", "values": ["华东"]}
    ]

    # 4. ALL granting groups missing required attribute -> fail-closed empty scope (1 = 0)
    res_empty = decision(
        ds,
        cfg,
        MemberBinding(groups=["grp_east", "grp_missing"], values={}),
        ["viewer"],
        has_admin_tier=False,
    )
    assert res_empty["row_mode"] == "empty"
    assert set(res_empty["missing_attrs"]) == {"region", "dept"}
    rls, _cls = rules_for(res_empty)
    assert len(rls) == 1 and rls[0].scope == {"mode": "empty", "groups": []}

    # 5. Strictest CLS merge across groups: mask_partial + deny -> deny
    res_both = decision(
        ds,
        cfg,
        MemberBinding(
            groups=["grp_east", "grp_south"],
            values={"region": ["华东", "华南"], "dept": ["销售"]},
        ),
        ["analyst"],
        has_admin_tier=False,
    )
    assert res_both["columns"]["phone"] == "deny"
    assert res_both["columns"]["secret"] == "deny"
    assert res_both["columns"]["home_address"] == "mask_partial"
    assert res_both["columns"]["amount"] == "allow"


@pytest.mark.asyncio
async def test_chat_export_denied_when_export_group_does_not_cover_message_dataset() -> None:
    export_ds = _make_dataset(["amount"])
    restricted_ds = _make_dataset(["amount"])
    cfg = Config(
        data_groups={
            "export_group": DataGroup(
                id="export_group",
                name="可导出组",
                can_export=True,
                extra_datasets=[export_ds.id],
            ),
            "restricted_group": DataGroup(
                id="restricted_group",
                name="仅查看组",
                can_export=False,
                extra_datasets=[restricted_ds.id],
            ),
        }
    )
    member = MemberBinding(groups=["export_group", "restricted_group"])
    export_scope = decision(export_ds, cfg, member, ["analyst"], has_admin_tier=False)
    restricted_scope = decision(restricted_ds, cfg, member, ["analyst"], has_admin_tier=False)
    assert export_scope["can_export"] is True
    assert restricted_scope["can_export"] is False

    ctx = UserSecurityContext(
        user_id=uuid.uuid4(),
        username="multi-group-user",
        email="multi-group@example.test",
        roles=["analyst"],
        capabilities=["results:export"],
        scopes={export_ds.id: export_scope, restricted_ds.id: restricted_scope},
    )
    msg = type(
        "Message",
        (),
        {
            "id": uuid.uuid4(),
            "role": "assistant",
            "metadata_json": {
                "dataset_id": str(restricted_ds.id),
                "access_stamp": ctx.stamp,
                "columns": ["amount"],
                "rows": [[42]],
            },
        },
    )()
    service = ChatService(repo=None, connector_resolver=lambda _ds: None)  # type: ignore[arg-type]
    service.get_owned_message = AsyncMock(return_value=msg)  # type: ignore[method-assign]
    service._audit_export = AsyncMock()  # type: ignore[method-assign]

    with pytest.raises(ForbiddenError) as exc_info:
        await service.export_message_result(msg.id, ctx)
    assert exc_info.value.code == "OPERATION_FORBIDDEN"
    service._audit_export.assert_awaited_once()


def test_when_column_absent_allow_all_vs_deny_all_and_override() -> None:
    dom_id = uuid.uuid4()
    dict_ds = _make_dataset(["item_id", "item_name"], domain_id=dom_id)
    cfg = Config(
        attributes={"belong_city": Attribute(name="belong_city", options=["深圳市"])},
        data_groups={
            "city_allow": DataGroup(
                id="city_allow",
                name="市局默认放行公共表",
                domains=[DomainGrant(domain_id=dom_id, include_future=True)],
                row_rule=RowRule(
                    mode="by_attributes",
                    conditions=[
                        RowCondition(attribute="belong_city", match_columns=["belong_city"])
                    ],
                    when_column_absent="allow_all",
                ),
            ),
            "city_strict": DataGroup(
                id="city_strict",
                name="市局严格拒绝无列表",
                domains=[DomainGrant(domain_id=dom_id, include_future=True)],
                row_rule=RowRule(
                    mode="by_attributes",
                    conditions=[
                        RowCondition(attribute="belong_city", match_columns=["belong_city"])
                    ],
                    when_column_absent="deny_all",
                ),
            ),
        },
    )

    res_allow = decision(
        dict_ds,
        cfg,
        MemberBinding(groups=["city_allow"], values={"belong_city": ["深圳市"]}),
        ["viewer"],
        has_admin_tier=False,
    )
    assert res_allow["row_mode"] == "all_rows"
    assert res_allow["absent_columns_allowed"] is True

    res_deny = decision(
        dict_ds,
        cfg,
        MemberBinding(groups=["city_strict"], values={"belong_city": ["深圳市"]}),
        ["viewer"],
        has_admin_tier=False,
    )
    assert res_deny["row_mode"] == "empty"
    assert res_deny["absent_column_blocked"] is True

    # Single-dataset override can deny_all even on an allow_all group
    cfg.data_groups["city_allow"].overrides[str(dict_ds.id)] = DatasetOverride(row_mode="deny_all")
    res_ov = decision(
        dict_ds,
        cfg,
        MemberBinding(groups=["city_allow"], values={"belong_city": ["深圳市"]}),
        ["viewer"],
        has_admin_tier=False,
    )
    assert res_ov["row_mode"] == "empty"


def test_admin_out_of_the_box_and_non_blocking_drift_reminder() -> None:
    ds = _make_dataset(["region", "amount", "new_margin"])
    # Empty config (just like fresh tenant or post-migration) -> admin is NEVER locked out!
    res_empty_cfg = decision(ds, Config(), MemberBinding(), ["admin"], has_admin_tier=True)
    assert res_empty_cfg["row_mode"] == "all_rows"
    assert res_empty_cfg["columns"] == {"region": "allow", "amount": "allow", "new_margin": "allow"}
    assert res_empty_cfg["unreviewed_columns"] == []

    # With known_columns baseline -> surfaces non-blocking unreviewed_columns reminder
    cfg = Config(known_columns={str(ds.id): ["region", "amount"]})
    res_drift = decision(ds, cfg, MemberBinding(), ["admin"], has_admin_tier=True)
    assert res_drift["columns"]["new_margin"] == "allow"
    assert res_drift["unreviewed_columns"] == ["new_margin"]


def test_synthetic_preview_executes_guardrail_filtered_and_empty() -> None:
    dom_id = uuid.uuid4()
    ds = _make_dataset(["region", "amount", "phone"], domain_id=dom_id)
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
    domain = Domain(id=dom_id, tenant_id=DEFAULT_TENANT_ID, code="sales", name="Sales")
    cfg = Config(
        attributes={"region": Attribute(name="region", options=["华东", "华南"])},
        data_groups={
            "sales_grp": DataGroup(
                id="sales_grp",
                name="销售组",
                domains=[DomainGrant(domain_id=dom_id, include_future=True)],
                row_rule=RowRule(
                    mode="by_attributes",
                    conditions=[RowCondition(attribute="region", match_columns=["region"])],
                ),
                column_rule=ColumnRule(sensitive_action="mask_partial", match_columns=["phone"]),
            )
        },
    )
    scope_ok = decision(
        ds,
        cfg,
        MemberBinding(groups=["sales_grp"], values={"region": ["华东"]}),
        ["viewer"],
        has_admin_tier=False,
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
    scope_empty = decision(
        ds,
        cfg,
        MemberBinding(groups=["sales_grp"], values={}),
        ["viewer"],
        has_admin_tier=False,
    )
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


async def test_access_v3_http_crud_and_sync_member_attributes(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    dom_id = seeded_users["viewer"]["domain_id"]
    src = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name="dw_v3",
        engine_type="postgres",
        credentials_encrypted="x",
        encryption_key_version=1,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    db_session.add(src)
    await db_session.flush()
    ds = Dataset(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom_id,
        datasource_id=src.id,
        code="sales_orders_v3",
        name="销售订单 V3",
        source_schema="public",
        source_table="sales_orders_v3",
        columns_json=[
            {"name": "region", "type": "VARCHAR"},
            {"name": "amount", "type": "NUMERIC"},
            {"name": "customer_phone", "type": "VARCHAR"},
        ],
        is_active=True,
    )
    db_session.add(ds)
    await db_session.commit()

    tok, _ = await _login(client, "admin", str(seeded_users["admin"]["password"]))
    headers = {"Authorization": f"Bearer {tok}"}

    # 1. Admin immediately sees dataset in /auth/me/permissions even with empty access_state!
    perms = (await client.get("/api/v1/auth/me/permissions", headers=headers)).json()
    assert any(
        d["dataset_code"] == "sales_orders_v3" for dom in perms["domains"] for d in dom["datasets"]
    )

    # 2. Create attribute `region`
    snap = (await client.get("/api/v1/access", headers=headers)).json()
    r1 = await client.put(
        "/api/v1/access",
        headers=headers,
        json={
            "revision": snap["revision"],
            "attribute": {"name": "region", "label": "所属大区", "options": ["华东", "华南"]},
        },
    )
    assert r1.status_code == 200, r1.text
    rev = r1.json()["revision"]

    # 3. Create domain-level DataGroup
    r2 = await client.put(
        "/api/v1/access",
        headers=headers,
        json={
            "revision": rev,
            "group": {
                "id": "east_sales",
                "name": "大区销售组",
                "description": "按大区过滤并脱敏手机",
                "can_export": True,
                "domains": [{"domain_id": str(dom_id), "include_future": True}],
                "extra_datasets": [],
                "row_rule": {
                    "mode": "by_attributes",
                    "conditions": [{"attribute": "region", "match_columns": ["region"]}],
                    "when_column_absent": "allow_all",
                },
                "column_rule": {
                    "sensitive_action": "mask_partial",
                    "match_columns": ["*phone"],
                },
                "overrides": {},
            },
        },
    )
    assert r2.status_code == 200, r2.text
    rev = r2.json()["revision"]

    # 4. Copy group
    r3 = await client.put(
        "/api/v1/access",
        headers=headers,
        json={
            "revision": rev,
            "copy_group": {"source_id": "east_sales", "name": "大区销售组-副本"},
        },
    )
    assert r3.status_code == 200, r3.text
    rev = r3.json()["revision"]

    # 5. Bind viewer to `east_sales` + `region=["华东"]` via single Account edit
    viewer_id = seeded_users["viewer"]["id"]
    r4 = await client.put(
        "/api/v1/access",
        headers=headers,
        json={
            "revision": rev,
            "account": {
                "id": str(viewer_id),
                "username": "viewer",
                "display_name": "Viewer User",
                "email": "viewer@example.com",
                "tier": "viewer",
                "is_super_admin": False,
                "groups": ["east_sales"],
                "values": {"region": ["华东"]},
                "active": True,
            },
        },
    )
    assert r4.status_code == 200, r4.text
    rev = r4.json()["revision"]

    # 6. Deleting a group with members must be blocked (400)
    r_del_fail = await client.put(
        "/api/v1/access",
        headers=headers,
        json={"revision": rev, "delete_group": "east_sales"},
    )
    assert r_del_fail.status_code == 400

    # 7. SELF_CHANGE forbids admin from modifying own account
    r_self = await client.put(
        "/api/v1/access",
        headers=headers,
        json={
            "revision": rev,
            "account": {
                "id": str(seeded_users["admin"]["id"]),
                "username": "admin",
                "display_name": "Admin",
                "email": "admin@example.com",
                "tier": "viewer",
                "groups": [],
                "values": {},
                "active": True,
            },
        },
    )
    assert r_self.status_code == 403
    assert r_self.json()["code"] == "SELF_CHANGE"

    # 8. Preview endpoint works for viewer on ds
    prev = await client.get(
        f"/api/v1/access/preview/{viewer_id}?dataset={ds.id}",
        headers=headers,
    )
    assert prev.status_code == 200, prev.text
    pbody = prev.json()
    assert pbody["tier"] == "viewer"
    assert pbody["can_export"] is True
    assert pbody["row_mode"] == "filtered"
    assert any(
        c["column"] == "customer_phone" and c["action"] == "mask_partial"
        for c in pbody["protection"]
    )

    # 9. restricted_columns_by_dataset picks up customer_phone
    restricted = await restricted_columns_by_dataset(db_session, tenant_id=DEFAULT_TENANT_ID)
    assert "customer_phone" in restricted[ds.id]

    # 10. Schema drift + ack_columns clears unreviewed_columns
    ds.columns_json = [*ds.columns_json, {"name": "vip_score", "type": "INT"}]
    state = await db_session.get(AccessState, DEFAULT_TENANT_ID)
    assert state is not None
    cfg = Config.model_validate(state.config)
    cfg.known_columns[str(ds.id)] = ["region", "amount", "customer_phone"]
    state.config = cfg.model_dump(mode="json")
    await db_session.commit()

    snap_drift = (await client.get("/api/v1/access", headers=headers)).json()
    ds_snap = next(d for d in snap_drift["datasets"] if d["id"] == str(ds.id))
    assert ds_snap["unreviewed_columns"] == ["vip_score"]

    r_ack = await client.put(
        "/api/v1/access",
        headers=headers,
        json={"revision": snap_drift["revision"], "ack_columns": {"dataset_id": str(ds.id)}},
    )
    assert r_ack.status_code == 200, r_ack.text
    snap_acked = (await client.get("/api/v1/access", headers=headers)).json()
    ds_acked = next(d for d in snap_acked["datasets"] if d["id"] == str(ds.id))
    assert ds_acked["unreviewed_columns"] == []

    # 11. sync_member_attributes preserves data group bindings
    await sync_member_attributes(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        user_id=viewer_id,
        values={"region": ["华东", "华南", "非法值"]},
    )
    await db_session.commit()
    viewer_obj = await db_session.get(User, viewer_id)
    assert viewer_obj is not None
    v_ctx = await build_context(db_session, viewer_obj, ["viewer"])
    assert v_ctx.properties == {"region": ["华东", "华南"]}
    assert v_ctx.data_groups == ["east_sales"]


async def test_same_name_groups_isolated_across_tenants_and_single_tenant_flag(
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

    sa_tok, sa_body = await _login(client, "platform_sa", "SuperPass!2026")
    assert sa_body["user"]["multi_tenant_enabled"] is False
    assert sa_body["user"]["tenant_count"] == 1
    assert sa_body["user"]["capabilities"] == ["platform:manage_tenants"]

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

    # Both tenants create a data group named "华东销售组" with independent export toggles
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
            "group": {"id": "east_grp", "name": "华东销售组", "can_export": True},
        },
    )
    r_b = await client.put(
        "/api/v1/access",
        headers={"Authorization": f"Bearer {b_tok}"},
        json={
            "revision": b_snap["revision"],
            "group": {"id": "east_grp", "name": "华东销售组", "can_export": False},
        },
    )
    assert r_a.status_code == 200, r_a.text
    assert r_b.status_code == 200, r_b.text

    a_grps = {
        g["id"]: g
        for g in (
            await client.get("/api/v1/access", headers={"Authorization": f"Bearer {a_tok}"})
        ).json()["data_groups"]
    }
    b_grps = {
        g["id"]: g
        for g in (
            await client.get("/api/v1/access", headers={"Authorization": f"Bearer {b_tok}"})
        ).json()["data_groups"]
    }
    assert a_grps["east_grp"]["can_export"] is True
    assert b_grps["east_grp"]["can_export"] is False


def test_alembic_0014_upgrade_and_downgrade_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from app.core.config import get_settings

    db_file = tmp_path / "mig0014.db"
    async_url = f"sqlite+aiosqlite:///{db_file}"
    sync_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", async_url)
    get_settings.cache_clear()

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    try:
        alembic_command.upgrade(cfg, "0013_simplify_access")
        eng = sa.create_engine(sync_url)
        pb_tid = uuid.uuid4()
        dom_id = uuid.uuid4()
        custom_role_id = uuid.uuid4()
        u_dev_id = uuid.uuid4()
        u_sz_id = uuid.uuid4()
        with eng.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO tenants "
                    "(id, code, name, status, plan, is_default, quota_json, settings_json) "
                    "VALUES (:id, 'police_bureau', '粤湾公安情指中心', "
                    "'active', 'standard', 0, '{}', '{}')"
                ),
                {"id": pb_tid.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO domains "
                    "(id, tenant_id, code, name, description, is_active, "
                    "egress_dlp_level, no_egress) "
                    "VALUES (:id, :tid, 'case_situation', '公安案件态势域', '', 1, 'L2', 0)"
                ),
                {"id": dom_id.hex, "tid": pb_tid.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO roles (id, tenant_id, name, description, scope, is_system) "
                    "VALUES (:id, :tid, 'v2_case_city', '', 'tenant', 0)"
                ),
                {"id": custom_role_id.hex, "tid": pb_tid.hex},
            )
            for uid, uname in ((u_dev_id, "case_dev"), (u_sz_id, "case_sz_analyst")):
                conn.execute(
                    sa.text(
                        "INSERT INTO users "
                        "(id, tenant_id, username, email, display_name, password_hash, is_active) "
                        "VALUES (:id, :tid, :u, :e, :u, 'x', 1)"
                    ),
                    {"id": uid.hex, "tid": pb_tid.hex, "u": uname, "e": f"{uname}@pb.local"},
                )
            conn.execute(
                sa.text("INSERT INTO user_roles (id, user_id, role_id) VALUES (:id, :uid, :rid)"),
                {"id": uuid.uuid4().hex, "uid": u_sz_id.hex, "rid": custom_role_id.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO access_state (tenant_id, revision, config) VALUES (:tid, 10, :cfg)"
                ),
                {
                    "tid": pb_tid.hex,
                    "cfg": json.dumps(
                        {
                            "attributes": {
                                "belong_city": {"name": "belong_city", "options": ["深圳市"]}
                            },
                            "members": {str(u_sz_id): {"values": {"belong_city": ["深圳市"]}}},
                            "role_defs": {},
                            "policies": [],
                            "dataset_classified": {},
                        }
                    ),
                },
            )

        # Upgrade to 0014
        alembic_command.upgrade(cfg, "0014_data_groups_access")
        with eng.begin() as conn:
            # Custom role v2_case_city removed; only built-in roles remain for police_bureau
            pb_roles = set(
                conn.execute(
                    sa.text("SELECT name FROM roles WHERE tenant_id = :tid"), {"tid": pb_tid.hex}
                ).scalars()
            )
            assert pb_roles == {"viewer", "analyst", "admin"}

            # case_dev repaired to analyst
            dev_roles = list(
                conn.execute(
                    sa.text(
                        "SELECT r.name FROM user_roles ur JOIN roles r ON r.id = ur.role_id "
                        "WHERE ur.user_id = :uid"
                    ),
                    {"uid": u_dev_id.hex},
                ).scalars()
            )
            assert dev_roles == ["analyst"]

            # AccessState upgraded to V3 with 3 police_bureau data_groups & preserved labels
            raw_cfg = conn.execute(
                sa.text("SELECT config FROM access_state WHERE tenant_id = :tid"),
                {"tid": pb_tid.hex},
            ).scalar_one()
            parsed = json.loads(raw_cfg) if isinstance(raw_cfg, str) else raw_cfg
            assert parsed["version"] == 3
            assert set(parsed["data_groups"].keys()) == {
                "case_prov_group",
                "case_city_group",
                "case_district_group",
            }
            assert parsed["members"][str(u_sz_id)]["groups"] == ["case_city_group"]
            assert parsed["members"][str(u_sz_id)]["values"] == {"belong_city": ["深圳市"]}

        # Downgrade back to 0013 preserves attributes & member values
        alembic_command.downgrade(cfg, "0013_simplify_access")
        with eng.begin() as conn:
            raw_cfg = conn.execute(
                sa.text("SELECT config FROM access_state WHERE tenant_id = :tid"),
                {"tid": pb_tid.hex},
            ).scalar_one()
            parsed = json.loads(raw_cfg) if isinstance(raw_cfg, str) else raw_cfg
            assert "data_groups" not in parsed
            assert parsed["members"][str(u_sz_id)]["values"] == {"belong_city": ["深圳市"]}
    finally:
        get_settings.cache_clear()
