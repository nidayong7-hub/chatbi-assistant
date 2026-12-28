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
    assert esc.json()["code"] == "ACCESS_V2_REQUIRED"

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

    path = "/api/v1/access"
    headers = _auth(admin_tok)
    for change in (dict(active=False), dict(roles=["viewer"])):
        me = dict(id=admin_id, username="admin", display_name="Admin", roles=["admin"])
        denied = await client.put(
            path, headers=headers, json=dict(revision=0, account={**me, **change})
        )
        assert denied.status_code == 403 and denied.json()["code"] == "SELF_CHANGE"
    account = dict(
        username="sales_west",
        email="sales_west@example.com",
        display_name="西南销售",
        password="StrongPassword!123",
        roles=["analyst"],
    )
    create_resp = await client.put(path, headers=headers, json=dict(revision=0, account=account))
    assert create_resp.status_code == 200, create_resp.text
    snap = await client.get(path, headers=headers)
    assert "sales_west" in snap.text
    assert "password_hash" not in snap.text and account["password"] not in snap.text
    dup = await client.put(path, headers=headers, json=dict(revision=1, account=account))
    assert dup.status_code == 400
    account.update(username="sales_bad", email="bad@example.com", values={"__proto__": "evil"})
    bad_attr = await client.put(path, headers=headers, json=dict(revision=1, account=account))
    assert bad_attr.status_code == 400
    assert (await client.get(path, headers=headers)).json()["revision"] == 1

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

    path = "/api/v1/access"
    headers = _auth(admin_tok)
    password = "TargetPass!2026"
    account = dict(username="revoke_target", display_name="Revoke Target", roles=["analyst"])
    attr = await client.put(
        path, headers=headers, json=dict(revision=0, attribute={"name": "region"})
    )
    assert attr.status_code == 200
    cr = await client.put(
        path, headers=headers, json=dict(revision=1, account={**account, "password": password})
    )
    assert cr.status_code == 200
    snap = (await client.get(path, headers=headers)).json()
    account["id"] = next(u["id"] for u in snap["users"] if u["username"] == "revoke_target")
    for rev, change in enumerate(
        [
            {"roles": ["viewer"]},
            {"values": {"region": "东"}},
            {"password": "Replacement-2026"},
            {"active": False},
        ],
        start=2,
    ):
        token, cookie = await _login(client, "revoke_target", password, test_settings)
        assert (await client.get("/api/v1/auth/me", headers=_auth(token))).status_code == 200
        account.update(change)
        result = await client.put(path, headers=headers, json=dict(revision=rev, account=account))
        assert result.status_code == 200, result.text
        password = account.pop("password", password)
        assert (await client.get("/api/v1/auth/me", headers=_auth(token))).status_code == 401
        client.cookies.clear()
        client.cookies.set(
            test_settings.refresh_cookie_name, cookie, path=test_settings.refresh_cookie_path
        )
        assert (await client.post("/api/v1/auth/refresh")).status_code == 401
    login = await client.post(
        "/api/v1/auth/login", json=dict(username="revoke_target", password=password)
    )
    assert login.status_code == 401 and login.json()["code"] == "ACCOUNT_DISABLED"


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

    path = "/api/v1/access"
    headers = _auth(admin_tok)
    policy = dict(
        dataset=str(dataset.id),
        role="viewer",
        columns={"order_id": "allow", "region": "allow", "customer_phone": "deny"},
    )

    async def put(revision=0, **kw):
        return await client.put(
            path, headers=headers, json=dict(revision=revision, policy={**policy, **kw})
        )

    bad = "region; DROP TABLE t"
    assert (await put(allow=[[dict(column=bad, source="org")]])).status_code == 400
    assert (await put(columns={bad: "allow"})).status_code == 400
    assert (await put(subject_type="all", subject_id=str(uuid.uuid4()))).status_code == 422
    assert (await put(role="unknown")).status_code == 400
    assert (await put(allow=[[dict(column="region", source="org")]])).status_code == 200
    assert (await put(1)).status_code == 200
    snap = (await client.get(path, headers=headers)).json()
    assert len(snap["policies"]) == 1 and not snap["policies"][0]["allow"]
    assert not snap["policies"][0]["all_rows"]
    for endpoint in ("rls-policies", "cls-policies", "domain-permissions"):
        old = await client.post("/api/v1/governance/" + endpoint, headers=headers, json={})
        assert old.status_code == 403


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
    assert not me_admin["allowed_domain_codes"]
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
        r = await client.get(
            "/api/v1/access/preview/" + users_by_name[uname]["id"],
            params={"dataset": str(sales_ds.id)},
            headers=_auth(admin_tok),
        )
        assert r.status_code == 200, r.text
        return r.json()

    p_admin = await _preview("admin")
    assert p_admin["reason"] and p_admin["rows"] == []
    for name in ("sales_east", "analyst_south"):
        allowed = await _preview(name)
        assert not allowed.get("reason") and allowed["policies"]
        assert {"column": "customer_phone", "action": "mask_partial"} in allowed["protection"]
        assert "guarded_sql" not in allowed
    restricted = await _preview("viewer_finance")
    assert not any(r["state"] == "ok" for r in restricted["rows"])
    assert {"column": "customer_phone", "action": "deny"} in restricted["protection"]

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
    path = "/api/v1/access"

    async def disable(rev, uid, username):
        account = dict(
            id=str(uid), username=username, display_name=username, roles=["admin"], active=False
        )
        return await client.put(path, headers=_auth(tok2), json=dict(revision=rev, account=account))

    assert (await disable(0, first_id, "admin")).status_code == 200
    assert (await disable(1, second.id, "admin2")).status_code == 403
    users = (await client.get(path, headers=_auth(tok2))).json()["users"]
    assert [u["username"] for u in users if u["active"] and "admin" in u["roles"]] == ["admin2"]
