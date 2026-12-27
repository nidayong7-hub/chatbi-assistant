"""Comprehensive governance API & RBAC/ABAC red-team security tests."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.core.config import Settings
from app.core.crypto import CredentialCipher
from app.core.security import hash_password
from app.db.models import (
    CLSPolicy,
    Dataset,
    DataSource,
    Domain,
    DomainPermission,
    RLSPolicy,
    Role,
    User,
    UserRole,
)
from app.modules.audit.projection import can_view_dev_trace
from app.modules.datasources.connectors.base import ColumnMeta, QueryResult, TableMeta
from app.modules.datasources.service import DatasourceService
from app.modules.explorer.schemas import ExplorerPreviewRequest
from app.modules.explorer.service import ExplorerService
from app.modules.query_guard import (
    QueryGuardError,
    SqlGlotQueryGuardrail,
    UserSecurityContext,
)
from app.scripts.seed_rbac_demo import seed_rbac_demo
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def _login(
    client: AsyncClient,
    username: str,
    password: str,
    settings: Settings,
) -> tuple[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    refresh = resp.cookies.get(settings.refresh_cookie_name)
    assert refresh is not None
    return token, refresh


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_governance_endpoints_reject_non_admin_and_self_escalation(
    client: AsyncClient,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    viewer_tok, _ = await _login(
        client,
        str(seeded_users["viewer"]["username"]),
        str(seeded_users["viewer"]["password"]),
        test_settings,
    )
    viewer_id = str(seeded_users["viewer"]["id"])

    # Read endpoints must return 403
    for path in (
        "/api/v1/governance/users",
        "/api/v1/governance/roles",
        "/api/v1/governance/options",
        "/api/v1/governance/domain-permissions",
        "/api/v1/governance/rls-policies",
        "/api/v1/governance/cls-policies",
    ):
        resp = await client.get(path, headers=_auth(viewer_tok))
        assert resp.status_code == 403, f"{path} returned {resp.status_code}"
        assert resp.headers["content-type"].startswith("application/problem+json")

    # Self-elevation attempt must be rejected with 403
    esc = await client.patch(
        f"/api/v1/governance/users/{viewer_id}",
        headers=_auth(viewer_tok),
        json={"roles": ["admin"]},
    )
    assert esc.status_code == 403
    assert esc.json()["code"] == "INSUFFICIENT_ROLE"

    # Non-admin preview attempt must be rejected
    prev = await client.post(
        "/api/v1/governance/preview-effective-access",
        headers=_auth(viewer_tok),
        json={"user_id": viewer_id},
    )
    assert prev.status_code == 403


@pytest.mark.asyncio
async def test_user_crud_never_exposes_password_hash_and_protects_last_admin(
    client: AsyncClient,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    admin_tok, _ = await _login(
        client,
        str(seeded_users["admin"]["username"]),
        str(seeded_users["admin"]["password"]),
        test_settings,
    )
    admin_id = str(seeded_users["admin"]["id"])

    # List users hides password_hash
    lst = await client.get("/api/v1/governance/users", headers=_auth(admin_tok))
    assert lst.status_code == 200
    body = lst.json()
    assert body["total"] >= 3
    assert "password_hash" not in lst.text
    for item in body["items"]:
        assert "password_hash" not in item
        assert "password" not in item

    # Cannot disable the last active admin
    disable_last = await client.patch(
        f"/api/v1/governance/users/{admin_id}",
        headers=_auth(admin_tok),
        json={"is_active": False},
    )
    assert disable_last.status_code == 409
    assert disable_last.json()["code"] == "LAST_ADMIN_PROTECTION"

    # Cannot demote the last active admin
    demote_last = await client.patch(
        f"/api/v1/governance/users/{admin_id}",
        headers=_auth(admin_tok),
        json={"roles": ["viewer"]},
    )
    assert demote_last.status_code == 409
    assert demote_last.json()["code"] == "LAST_ADMIN_PROTECTION"

    # Create a new analyst user
    create_resp = await client.post(
        "/api/v1/governance/users",
        headers=_auth(admin_tok),
        json={
            "username": "sales_west",
            "email": "sales_west@example.com",
            "display_name": "西南销售",
            "password": "StrongPassword!123",
            "roles": ["analyst"],
            "attributes_json": {"region": ["西南"], "dept": "sales"},
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    assert created["username"] == "sales_west"
    assert "password_hash" not in create_resp.text
    assert "StrongPassword!123" not in create_resp.text

    # Duplicate username rejected with 409
    dup = await client.post(
        "/api/v1/governance/users",
        headers=_auth(admin_tok),
        json={
            "username": "sales_west",
            "email": "other@example.com",
            "display_name": "Dup",
            "password": "StrongPassword!123",
            "roles": ["viewer"],
        },
    )
    assert dup.status_code == 409
    assert dup.json()["code"] == "USER_ALREADY_EXISTS"

    # Reserved/invalid attribute keys rejected with 422
    bad_attr = await client.patch(
        f"/api/v1/governance/users/{created['id']}",
        headers=_auth(admin_tok),
        json={"attributes_json": {"__proto__": "evil"}},
    )
    assert bad_attr.status_code == 422

    # Roles endpoint includes member counts & capabilities
    roles_resp = await client.get("/api/v1/governance/roles", headers=_auth(admin_tok))
    assert roles_resp.status_code == 200
    role_map = {r["name"]: r for r in roles_resp.json()["items"]}
    assert role_map["admin"]["member_count"] == 1
    assert "governance:manage" in role_map["admin"]["capabilities"]
    assert role_map["analyst"]["member_count"] == 1


@pytest.mark.asyncio
async def test_session_and_access_token_immediately_revoked_on_changes(
    client: AsyncClient,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    admin_tok, _ = await _login(
        client,
        str(seeded_users["admin"]["username"]),
        str(seeded_users["admin"]["password"]),
        test_settings,
    )

    # Create target user
    cr = await client.post(
        "/api/v1/governance/users",
        headers=_auth(admin_tok),
        json={
            "username": "revoke_target",
            "email": "revoke@example.com",
            "display_name": "Revoke Target",
            "password": "TargetPass!2026",
            "roles": ["analyst"],
            "attributes_json": {"region": ["华东"]},
        },
    )
    assert cr.status_code == 201
    target_id = cr.json()["id"]

    # 1. Role change immediately invalidates access & refresh tokens
    t1, r1 = await _login(client, "revoke_target", "TargetPass!2026", test_settings)
    assert (await client.get("/api/v1/auth/me", headers=_auth(t1))).status_code == 200
    upd_role = await client.patch(
        f"/api/v1/governance/users/{target_id}",
        headers=_auth(admin_tok),
        json={"roles": ["viewer"]},
    )
    assert upd_role.status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=_auth(t1))).status_code == 401
    client.cookies.set(
        test_settings.refresh_cookie_name, r1, path=test_settings.refresh_cookie_path
    )
    assert (await client.post("/api/v1/auth/refresh")).status_code == 401

    # 2. Attribute tightening immediately invalidates access & refresh tokens
    t2, r2 = await _login(client, "revoke_target", "TargetPass!2026", test_settings)
    upd_attr = await client.patch(
        f"/api/v1/governance/users/{target_id}",
        headers=_auth(admin_tok),
        json={"attributes_json": {"region": ["华南"]}},
    )
    assert upd_attr.status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=_auth(t2))).status_code == 401
    client.cookies.set(
        test_settings.refresh_cookie_name, r2, path=test_settings.refresh_cookie_path
    )
    assert (await client.post("/api/v1/auth/refresh")).status_code == 401

    # 3. Password reset revokes old sessions and accepts new password
    t3, r3 = await _login(client, "revoke_target", "TargetPass!2026", test_settings)
    rp = await client.post(
        f"/api/v1/governance/users/{target_id}/reset-password",
        headers=_auth(admin_tok),
        json={"new_password": "NewTargetPass!2027"},
    )
    assert rp.status_code == 200
    assert rp.json()["sessions_revoked"] >= 1
    assert (await client.get("/api/v1/auth/me", headers=_auth(t3))).status_code == 401
    client.cookies.set(
        test_settings.refresh_cookie_name, r3, path=test_settings.refresh_cookie_path
    )
    assert (await client.post("/api/v1/auth/refresh")).status_code == 401

    # 4. Disabling user immediately blocks active access token and future login
    t4, r4 = await _login(client, "revoke_target", "NewTargetPass!2027", test_settings)
    dis = await client.patch(
        f"/api/v1/governance/users/{target_id}",
        headers=_auth(admin_tok),
        json={"is_active": False},
    )
    assert dis.status_code == 200
    me_after = await client.get("/api/v1/auth/me", headers=_auth(t4))
    assert me_after.status_code == 401
    assert me_after.json()["code"] == "ACCOUNT_DISABLED"
    client.cookies.set(
        test_settings.refresh_cookie_name, r4, path=test_settings.refresh_cookie_path
    )
    assert (await client.post("/api/v1/auth/refresh")).status_code == 401


@pytest.mark.asyncio
async def test_policy_crud_blocks_sql_injection_and_validates_subjects(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    admin_tok, _ = await _login(
        client,
        str(seeded_users["admin"]["username"]),
        str(seeded_users["admin"]["password"]),
        test_settings,
    )
    ds_src = DataSource(
        name="Gov Test PG",
        engine_type="postgresql",
        connection_meta_json={"host": "127.0.0.1", "database": "demo"},
        credentials_encrypted=CredentialCipher(test_settings.get_credentials_key_bytes()).encrypt(
            '{"password": "pw"}'
        ),
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    db_session.add(ds_src)
    await db_session.flush()
    domain = (await db_session.execute(select(Domain).where(Domain.code == "sales"))).scalar_one()
    dataset = Dataset(
        domain_id=domain.id,
        datasource_id=ds_src.id,
        code="dws_sales_orders",
        name="销售订单宽表",
        source_schema="public",
        source_table="dws_sales_orders",
        columns_json=[
            {"name": "order_id", "type": "varchar"},
            {"name": "region", "type": "varchar"},
            {"name": "customer_phone", "type": "varchar"},
        ],
    )
    db_session.add(dataset)
    await db_session.commit()

    # Reject SQL injection in RLS column
    bad_rls = await client.post(
        "/api/v1/governance/rls-policies",
        headers=_auth(admin_tok),
        json={
            "dataset_id": str(dataset.id),
            "name": "Evil",
            "subject_type": "all",
            "predicate": {"column": "region; DROP TABLE users--", "op": "in", "attr_key": "region"},
        },
    )
    assert bad_rls.status_code == 422

    # Reject SQL injection in CLS column
    bad_cls = await client.post(
        "/api/v1/governance/cls-policies",
        headers=_auth(admin_tok),
        json={
            "dataset_id": str(dataset.id),
            "column_name": "customer_phone' OR 1=1--",
            "subject_type": "all",
            "action": "deny",
        },
    )
    assert bad_cls.status_code == 422

    # Reject subject_type='all' with subject_id
    bad_sub = await client.post(
        "/api/v1/governance/rls-policies",
        headers=_auth(admin_tok),
        json={
            "dataset_id": str(dataset.id),
            "name": "BadSub",
            "subject_type": "all",
            "subject_id": str(uuid.uuid4()),
            "predicate": {"column": "region", "op": "in", "attr_key": "region"},
        },
    )
    assert bad_sub.status_code == 422

    # Valid RLS CRUD
    rls_cr = await client.post(
        "/api/v1/governance/rls-policies",
        headers=_auth(admin_tok),
        json={
            "dataset_id": str(dataset.id),
            "name": "大区隔离",
            "subject_type": "all",
            "predicate": {
                "column": "region",
                "op": "in",
                "attr_key": "region",
                "bypass_roles": ["admin"],
            },
            "priority": 10,
        },
    )
    assert rls_cr.status_code == 201, rls_cr.text
    rls_id = rls_cr.json()["id"]

    rls_patch = await client.patch(
        f"/api/v1/governance/rls-policies/{rls_id}",
        headers=_auth(admin_tok),
        json={"is_active": False, "priority": 20},
    )
    assert rls_patch.status_code == 200
    assert rls_patch.json()["is_active"] is False
    assert rls_patch.json()["priority"] == 20

    assert (
        await client.delete(f"/api/v1/governance/rls-policies/{rls_id}", headers=_auth(admin_tok))
    ).status_code == 200


@pytest.mark.asyncio
async def test_preview_effective_access_and_four_role_contrast(
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    # Seed datasource, datasets, and run idempotent RBAC demo seed TWICE
    ds_src = DataSource(
        name="Contrast PG",
        engine_type="postgresql",
        connection_meta_json={"host": "127.0.0.1", "database": "demo"},
        credentials_encrypted=CredentialCipher(test_settings.get_credentials_key_bytes()).encrypt(
            '{"password": "pw"}'
        ),
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    db_session.add(ds_src)
    sales_dom = Domain(code="sales", name="销售分析域", egress_dlp_level="L1")
    omni_dom = Domain(code="omni_retail", name="全渠道零售域", egress_dlp_level="L1")
    db_session.add_all([sales_dom, omni_dom])
    await db_session.flush()

    sales_ds = Dataset(
        domain_id=sales_dom.id,
        datasource_id=ds_src.id,
        code="dws_sales_orders",
        name="销售订单宽表",
        source_schema="public",
        source_table="dws_sales_orders",
        columns_json=[
            {"name": "order_id", "type": "varchar"},
            {"name": "region", "type": "varchar"},
            {"name": "gmv_amount", "type": "decimal"},
            {"name": "customer_phone", "type": "varchar"},
        ],
    )
    omni_ds = Dataset(
        domain_id=omni_dom.id,
        datasource_id=ds_src.id,
        code="dws_omni_retail_orders",
        name="全渠道零售订单",
        source_schema="public",
        source_table="dws_omni_retail_orders",
        columns_json=[{"name": "order_id", "type": "bigint"}, {"name": "region", "type": "text"}],
    )
    db_session.add_all([sales_ds, omni_ds])
    await db_session.commit()

    # Run seed twice to prove idempotency
    s1 = await seed_rbac_demo(db_session, test_settings, demo_password="DemoContrast!2026")
    s2 = await seed_rbac_demo(db_session, test_settings, demo_password="DemoContrast!2026")
    assert len(s1["users"]) == 4
    assert all(u["status"] == "updated" for u in s2["users"])

    # Ensure policy counts did not duplicate
    rls_rows = list((await db_session.execute(select(RLSPolicy))).scalars().all())
    cls_rows = list((await db_session.execute(select(CLSPolicy))).scalars().all())
    perm_rows = list((await db_session.execute(select(DomainPermission))).scalars().all())
    assert len(rls_rows) == 2
    assert len(cls_rows) == 3
    assert len(perm_rows) == 3

    admin_tok, _ = await _login(client, "admin", "DemoContrast!2026", test_settings)

    # /auth/me includes allowed_domain_codes & capabilities
    me_admin = (await client.get("/api/v1/auth/me", headers=_auth(admin_tok))).json()
    assert "sales" in me_admin["allowed_domain_codes"]
    assert "governance:manage" in me_admin["capabilities"]

    east_tok, _ = await _login(client, "sales_east", "DemoContrast!2026", test_settings)
    me_east = (await client.get("/api/v1/auth/me", headers=_auth(east_tok))).json()
    assert "governance:manage" not in me_east["capabilities"]
    assert set(me_east["allowed_domain_codes"]) == {"sales", "omni_retail"}

    viewer_tok, _ = await _login(client, "viewer_finance", "DemoContrast!2026", test_settings)
    me_viewer = (await client.get("/api/v1/auth/me", headers=_auth(viewer_tok))).json()
    assert me_viewer["allowed_domain_codes"] == ["sales"]
    assert "chat:unmodeled_query" not in me_viewer["capabilities"]

    # Fetch users by username for preview calls
    users_by_name = {
        u["username"]: u
        for u in (await client.get("/api/v1/governance/users", headers=_auth(admin_tok))).json()[
            "items"
        ]
    }

    async def _preview(uname: str) -> dict[str, Any]:
        r = await client.post(
            "/api/v1/governance/preview-effective-access",
            headers=_auth(admin_tok),
            json={"user_id": users_by_name[uname]["id"], "dataset_id": str(sales_ds.id)},
        )
        assert r.status_code == 200, r.text
        return r.json()  # type: ignore[no-any-return]

    p_admin = await _preview("admin")
    assert p_admin["fail_closed_triggered"] is False
    assert p_admin["applied_rls_policies"] == []
    assert p_admin["applied_cls_columns"] == []
    assert p_admin["matched_rls_policies"][0]["status"] == "bypassed"
    admin_col_map = {c["column_name"]: c["action"] for c in p_admin["column_policies"]}
    assert admin_col_map["customer_phone"] == "allow"

    p_east = await _preview("sales_east")
    assert p_east["fail_closed_triggered"] is False
    assert "华东" in (p_east["guarded_sql"] or "")
    assert "customer_phone" in p_east["applied_cls_columns"]
    east_col_map = {c["column_name"]: c["action"] for c in p_east["column_policies"]}
    assert east_col_map["customer_phone"] == "mask_partial"

    p_south = await _preview("analyst_south")
    assert p_south["fail_closed_triggered"] is False
    assert "华南" in (p_south["guarded_sql"] or "")
    assert "customer_phone" in p_south["applied_cls_columns"]

    p_viewer = await _preview("viewer_finance")
    assert p_viewer["fail_closed_triggered"] is True
    assert "1 = 0" in (p_viewer["guarded_sql"] or "")
    viewer_col_map = {c["column_name"]: c["action"] for c in p_viewer["column_policies"]}
    assert viewer_col_map["customer_phone"] == "deny"

    # Viewer cannot query denied column directly through Guardrail
    guardrail = SqlGlotQueryGuardrail()
    viewer_ctx = UserSecurityContext(
        user_id=uuid.UUID(users_by_name["viewer_finance"]["id"]),
        username="viewer_finance",
        email="viewer_finance@chatbi.local",
        roles=["viewer"],
        attributes_json={"dept": "finance"},
        allowed_domain_ids=[sales_dom.id],
    )
    assert not can_view_dev_trace(viewer_ctx)

    # Verify Explorer preview executes distinct SQL per role & blocks viewer from bare tables
    class _FakeConnector:
        dialect = "postgres"

        def __init__(self) -> None:
            self.last_sql = ""

        async def list_tables(self, include_columns: bool = True) -> list[TableMeta]:
            return [
                TableMeta(
                    schema_name="public",
                    table_name="dws_sales_orders",
                    columns=[
                        ColumnMeta(name="order_id", data_type="varchar", is_primary_key=True),
                        ColumnMeta(name="region", data_type="varchar"),
                        ColumnMeta(name="customer_phone", data_type="varchar"),
                    ],
                ),
                TableMeta(
                    schema_name="public",
                    table_name="unregistered_secret_table",
                    columns=[ColumnMeta(name="secret", data_type="text")],
                ),
            ]

        async def execute_sync(
            self, sql: str, timeout_seconds: int = 30, max_rows: int = 100
        ) -> QueryResult:
            self.last_sql = sql
            return QueryResult(
                columns=["order_id", "region"],
                rows=[],
                row_count=0,
                duration_ms=1,
                truncated=False,
            )

    fake_conn = _FakeConnector()
    from app.modules.datasources.repository import DatasourceRepository

    ds_svc = DatasourceService(DatasourceRepository(db_session), test_settings)
    ds_svc.build_connector_for = lambda _ds: fake_conn  # type: ignore[method-assign]
    explorer = ExplorerService(db_session, ds_svc, guardrail)

    # Viewer cannot see unregistered bare table in tree
    viewer_tree = await explorer.get_tree(ds_src.id, viewer_ctx)
    assert [t.id for t in viewer_tree.tables] == ["dws_sales_orders"]

    # Viewer preview omits customer_phone and enforces 1 = 0
    prev_res = await explorer.preview_table(
        ds_src.id,
        "public.dws_sales_orders",
        ExplorerPreviewRequest(page=1, page_size=10),
        viewer_ctx,
    )
    assert "customer_phone" not in prev_res.columns
    assert "1 = 0" in fake_conn.last_sql

    # Direct bare table access by viewer raises 403
    with pytest.raises(Exception) as exc_info:
        await explorer.get_table_schema(ds_src.id, "public.unregistered_secret_table", viewer_ctx)
    assert "TABLE_NOT_REGISTERED" in str(getattr(exc_info.value, "code", ""))

    # Guardrail blocks denied column in explicit SQL
    from app.modules.nl2sql.policy_loader import resolve_dataset_bundle

    bundle = await resolve_dataset_bundle(
        db_session, user_ctx=viewer_ctx, dataset_id=sales_ds.id, require_datasource_ready=False
    )
    with pytest.raises(QueryGuardError) as qg_err:
        guardrail.validate_and_rewrite(
            "SELECT customer_phone FROM public.dws_sales_orders",
            user_ctx=viewer_ctx,
            dataset_cfg=bundle.build_guard_config(),
            source_dialect="postgres",
        )
    assert qg_err.value.reason_code == "CLS_COLUMN_DENIED"


@pytest.mark.asyncio
async def test_second_admin_allows_disabling_first_admin(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    admin_role = (await db_session.execute(select(Role).where(Role.name == "admin"))).scalar_one()
    second = User(
        username="admin2",
        email="admin2@example.com",
        display_name="Second Admin",
        password_hash=hash_password("Admin2Pass!2026"),
        is_active=True,
    )
    db_session.add(second)
    await db_session.flush()
    db_session.add(UserRole(user_id=second.id, role_id=admin_role.id))
    await db_session.commit()

    tok2, _ = await _login(client, "admin2", "Admin2Pass!2026", test_settings)
    first_id = str(seeded_users["admin"]["id"])
    dis = await client.patch(
        f"/api/v1/governance/users/{first_id}",
        headers=_auth(tok2),
        json={"is_active": False},
    )
    assert dis.status_code == 200
    assert dis.json()["is_active"] is False

    # Now disabling admin2 (the last remaining active admin) must fail with 409
    dis2 = await client.patch(
        f"/api/v1/governance/users/{second.id}",
        headers=_auth(tok2),
        json={"is_active": False},
    )
    assert dis2.status_code == 409
    assert dis2.json()["code"] == "LAST_ADMIN_PROTECTION"
