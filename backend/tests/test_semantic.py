"""Tests for Semantic Layer governance CRUD, authz, YAML I/O, seed, and hybrid search."""

from __future__ import annotations

import uuid

from app.core.security import hash_password
from app.db.models import DataSource, Domain, DomainPermission, Role, User, UserRole
from app.db.models.semantic import Dataset, Metric
from app.modules.semantic.seed import SALES_DEMO_YAML, seed_sales_demo_pack
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def _login(client: AsyncClient, username: str, password: str) -> str:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


async def _create_datasource(db_session: AsyncSession, name: str = "pg_sales") -> DataSource:
    ds = DataSource(
        name=name,
        engine_type="postgresql",
        connection_meta_json={"host": "10.0.0.5", "port": 5432, "database": "dw_sales"},
        credentials_encrypted="v1:dummy",
        encryption_key_version="v1",
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    db_session.add(ds)
    await db_session.commit()
    await db_session.refresh(ds)
    return ds


async def test_semantic_crud_and_authz_governance(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    ds = await _create_datasource(db_session)
    admin_tok = await _login(client, "admin", str(seeded_users["admin"]["password"]))
    viewer_tok = await _login(client, "viewer", str(seeded_users["viewer"]["password"]))
    admin_h = {"Authorization": f"Bearer {admin_tok}"}
    viewer_h = {"Authorization": f"Bearer {viewer_tok}"}

    # Unauthenticated blocked
    assert (await client.get("/api/v1/semantic/domains")).status_code == 401

    # Viewer cannot create domains
    assert (
        await client.post(
            "/api/v1/semantic/domains",
            json={"code": "finance", "name": "财务域"},
            headers=viewer_h,
        )
    ).status_code == 403

    # Admin creates a restricted finance domain (no_egress=True)
    dom_resp = await client.post(
        "/api/v1/semantic/domains",
        json={
            "code": "finance",
            "name": "财务分析域",
            "description": "高敏财务利润口径",
            "egress_dlp_level": "L1",
            "no_egress": True,
        },
        headers=admin_h,
    )
    assert dom_resp.status_code == 201
    finance_domain_id = dom_resp.json()["id"]
    assert dom_resp.json()["no_egress"] is True

    # Viewer only sees 'sales' (allowed), NOT 'finance'
    v_doms = await client.get("/api/v1/semantic/domains", headers=viewer_h)
    assert v_doms.status_code == 200
    assert [d["code"] for d in v_doms.json()] == ["sales"]
    assert (
        await client.get(f"/api/v1/semantic/domains/{finance_domain_id}", headers=viewer_h)
    ).status_code == 403

    # Admin creates Dataset, Metric (draft -> certified), Dimension, Rule, GoldenSQL
    dataset_resp = await client.post(
        "/api/v1/semantic/datasets",
        json={
            "domain_id": finance_domain_id,
            "datasource_id": str(ds.id),
            "code": "fin_pnl",
            "name": "利润表",
            "source_schema": "dw_fin",
            "source_table": "dws_pnl",
            "default_time_column": "period_month",
            "no_egress": True,
        },
        headers=admin_h,
    )
    assert dataset_resp.status_code == 201
    dataset_id = dataset_resp.json()["id"]

    metric_resp = await client.post(
        "/api/v1/semantic/metrics",
        json={
            "dataset_id": dataset_id,
            "code": "gross_margin",
            "name": "毛利率",
            "expression_sql": "SUM(gross_profit) / NULLIF(SUM(net_rev), 0)",
            "unit": "%",
            "synonyms_json": ["毛利占比"],
        },
        headers=admin_h,
    )
    assert metric_resp.status_code == 201
    metric_id = metric_resp.json()["id"]
    assert metric_resp.json()["status"] == "draft"

    # Viewer cannot certify metric
    assert (
        await client.post(
            f"/api/v1/semantic/metrics/{metric_id}/status",
            json={"status": "certified"},
            headers=viewer_h,
        )
    ).status_code == 403

    # Admin certifies metric
    cert = await client.post(
        f"/api/v1/semantic/metrics/{metric_id}/status",
        json={"status": "certified", "version": "v1.1", "change_note": "财务复核通过"},
        headers=admin_h,
    )
    assert cert.status_code == 200
    assert cert.json()["status"] == "certified"
    assert cert.json()["version"] == "v1.1"

    # Create Dimension
    dim_resp = await client.post(
        "/api/v1/semantic/dimensions",
        json={
            "dataset_id": dataset_id,
            "code": "dept",
            "name": "部门",
            "column_expr": "dept_name",
            "enum_values_json": ["华东", "华南"],
        },
        headers=admin_h,
    )
    assert dim_resp.status_code == 201
    dim_id = dim_resp.json()["id"]

    # Create BusinessRule
    rule_resp = await client.post(
        "/api/v1/semantic/rules",
        json={
            "domain_id": finance_domain_id,
            "dataset_id": dataset_id,
            "code": "fin_excl_interco",
            "title": "剔除关联交易",
            "rule_text": "合并报表默认剔除集团内部关联交易。",
            "rule_type": "default_filter",
            "sql_expr": "is_intercompany = false",
            "priority": 10,
        },
        headers=admin_h,
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    # Create GoldenSQL (pending -> verified)
    gs_resp = await client.post(
        "/api/v1/semantic/golden-sqls",
        json={
            "dataset_id": dataset_id,
            "code": "gs_pnl_margin",
            "question": "各部门毛利率是多少？",
            "sql_text": (
                "SELECT dept_name, SUM(gross_profit)/NULLIF(SUM(net_rev),0) "
                "FROM dw_fin.dws_pnl GROUP BY dept_name"
            ),
            "metric_codes_json": ["gross_margin"],
        },
        headers=admin_h,
    )
    assert gs_resp.status_code == 201
    gs_id = gs_resp.json()["id"]
    assert gs_resp.json()["is_verified"] is False

    ver_resp = await client.post(
        f"/api/v1/semantic/golden-sqls/{gs_id}/verify",
        json={"is_verified": True},
        headers=admin_h,
    )
    assert ver_resp.status_code == 200
    assert ver_resp.json()["status"] == "verified"

    # Analyst with manage permission on 'finance' can create draft metric,
    # CANNOT certify or disable no_egress
    analyst_role = (
        await db_session.execute(select(Role).where(Role.name == "analyst"))
    ).scalar_one()
    analyst = User(
        email="steward@example.com",
        username="steward",
        display_name="Steward",
        password_hash=hash_password("StewardPass!2026"),
        is_active=True,
    )
    db_session.add(analyst)
    await db_session.flush()
    db_session.add_all(
        [
            UserRole(user_id=analyst.id, role_id=analyst_role.id),
            DomainPermission(
                domain_id=uuid.UUID(finance_domain_id),
                subject_type="user",
                subject_id=analyst.id,
                permission="manage",
            ),
        ]
    )
    await db_session.commit()

    steward_tok = await _login(client, "steward", "StewardPass!2026")
    steward_h = {"Authorization": f"Bearer {steward_tok}"}

    draft_m = await client.post(
        "/api/v1/semantic/metrics",
        json={
            "dataset_id": dataset_id,
            "code": "ebitda",
            "name": "EBITDA",
            "expression_sql": "SUM(ebitda_amount)",
            "status": "draft",
        },
        headers=steward_h,
    )
    assert draft_m.status_code == 201
    assert (
        await client.patch(
            f"/api/v1/semantic/datasets/{dataset_id}",
            json={"no_egress": False},
            headers=steward_h,
        )
    ).status_code == 403
    assert (
        await client.post(
            f"/api/v1/semantic/metrics/{draft_m.json()['id']}/status",
            json={"status": "certified"},
            headers=steward_h,
        )
    ).status_code == 403

    # Cleanup deletes
    assert (
        await client.delete(f"/api/v1/semantic/golden-sqls/{gs_id}", headers=admin_h)
    ).status_code == 200
    assert (
        await client.delete(f"/api/v1/semantic/rules/{rule_id}", headers=admin_h)
    ).status_code == 200
    assert (
        await client.delete(f"/api/v1/semantic/dimensions/{dim_id}", headers=admin_h)
    ).status_code == 200
    assert (
        await client.delete(f"/api/v1/semantic/metrics/{metric_id}", headers=admin_h)
    ).status_code == 200
    assert (
        await client.delete(f"/api/v1/semantic/datasets/{dataset_id}", headers=admin_h)
    ).status_code == 200
    assert (
        await client.delete(f"/api/v1/semantic/domains/{finance_domain_id}", headers=admin_h)
    ).status_code == 200


async def test_yaml_import_export_idempotent_and_validation(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    ds = await _create_datasource(db_session)
    admin_tok = await _login(client, "admin", str(seeded_users["admin"]["password"]))
    viewer_tok = await _login(client, "viewer", str(seeded_users["viewer"]["password"]))
    admin_h = {"Authorization": f"Bearer {admin_tok}"}
    viewer_h = {"Authorization": f"Bearer {viewer_tok}"}

    # Viewer cannot import YAML
    assert (
        await client.post(
            "/api/v1/semantic/yaml/import",
            json={"yaml_content": SALES_DEMO_YAML, "default_datasource_id": str(ds.id)},
            headers=viewer_h,
        )
    ).status_code == 403

    # Invalid YAML syntax -> 400
    bad_syntax = await client.post(
        "/api/v1/semantic/yaml/import",
        json={"yaml_content": "domain: [unclosed"},
        headers=admin_h,
    )
    assert bad_syntax.status_code == 400
    assert bad_syntax.json()["code"] == "YAML_SYNTAX_ERROR"

    # Invalid schema / bad dataset_code ref -> 422
    bad_ref = """
version: "1.0"
domain: {code: ops, name: 运营域}
datasets: []
business_rules:
  - {title: Bad Rule, rule_text: missing ds, dataset_code: ghost_ds}
"""
    r_bad_ref = await client.post(
        "/api/v1/semantic/yaml/import",
        json={"yaml_content": bad_ref},
        headers=admin_h,
    )
    assert r_bad_ref.status_code == 422
    assert r_bad_ref.json()["code"] == "YAML_INVALID_REF"

    # Dry run does not persist datasets/metrics
    dry = await client.post(
        "/api/v1/semantic/yaml/import",
        json={
            "yaml_content": SALES_DEMO_YAML,
            "default_datasource_id": str(ds.id),
            "dry_run": True,
        },
        headers=admin_h,
    )
    assert dry.status_code == 200
    assert dry.json()["dry_run"] is True
    assert dry.json()["created"]["metrics"] == 4
    assert len((await db_session.execute(select(Dataset))).scalars().all()) == 0

    # First real import creates everything
    first = await client.post(
        "/api/v1/semantic/yaml/import",
        json={"yaml_content": SALES_DEMO_YAML, "default_datasource_id": str(ds.id)},
        headers=admin_h,
    )
    assert first.status_code == 200
    assert first.json()["created"]["datasets"] == 1
    assert first.json()["created"]["metrics"] == 4
    assert first.json()["created"]["dimensions"] == 6
    assert first.json()["created"]["business_rules"] == 3
    assert first.json()["created"]["golden_sqls"] == 2

    # Second import is completely idempotent (zero created, zero updated)
    second = await client.post(
        "/api/v1/semantic/yaml/import",
        json={"yaml_content": SALES_DEMO_YAML, "default_datasource_id": str(ds.id)},
        headers=admin_h,
    )
    assert second.status_code == 200
    assert second.json()["created"] == {}
    assert second.json()["updated"] == {}
    assert second.json()["unchanged"]["metrics"] == 4

    # Export YAML and re-import roundtrip -> unchanged
    exp_yaml = await client.get(
        "/api/v1/semantic/yaml/export?domain_code=sales&format=yaml", headers=viewer_h
    )
    assert exp_yaml.status_code == 200
    assert "application/x-yaml" in exp_yaml.headers["content-type"]

    exp_json = await client.get(
        "/api/v1/semantic/yaml/export?domain_code=sales&format=json", headers=admin_h
    )
    assert exp_json.status_code == 200
    assert exp_json.json()["counts"]["metrics"] == 4

    reimport = await client.post(
        "/api/v1/semantic/yaml/import",
        json={"yaml_content": exp_yaml.text},
        headers=admin_h,
    )
    assert reimport.status_code == 200
    assert reimport.json()["created"] == {}
    assert reimport.json()["updated"] == {}

    # 4-Tab workspace matches frontend/src/types/contracts.ts shape
    ws = await client.get("/api/v1/semantic/workspace/sales", headers=viewer_h)
    assert ws.status_code == 200
    ws_data = ws.json()
    assert ws_data["domain"]["code"] == "sales"
    assert len(ws_data["metrics"]) == 4
    assert ws_data["metrics"][0]["status"] == "已认证"
    assert "noEgress" in ws_data["metrics"][0]
    assert len(ws_data["dimensions"]) == 6
    assert any(d["code"] == "customer_phone" and d["noEgressEntity"] for d in ws_data["dimensions"])
    assert len(ws_data["rules"]) == 3
    assert ws_data["rules"][0]["priority"] == "P0 强制"
    assert len(ws_data["goldenSqls"]) == 2
    assert ws_data["goldenSqls"][0]["status"] == "已验证"


async def test_sales_demo_seed_and_hybrid_search_with_authz(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    admin_tok = await _login(client, "admin", str(seeded_users["admin"]["password"]))
    viewer_tok = await _login(client, "viewer", str(seeded_users["viewer"]["password"]))
    admin_h = {"Authorization": f"Bearer {admin_tok}"}
    viewer_h = {"Authorization": f"Bearer {viewer_tok}"}

    # Trigger built-in demo seed via API (creates fail-closed placeholder DS when none exists)
    seed_r = await client.post("/api/v1/semantic/seed/sales-demo", headers=admin_h)
    assert seed_r.status_code == 200
    assert seed_r.json()["created"]["metrics"] == 4

    # Calling seed_sales_demo_pack again directly is idempotent
    seed_r2 = await seed_sales_demo_pack(db_session)
    assert seed_r2.created == {}
    assert seed_r2.updated == {}

    # Add a restricted domain + metric with secret keyword to test authz isolation in search
    ds = (await db_session.execute(select(DataSource).limit(1))).scalar_one()
    secret_dom = Domain(code="hr_secret", name="薪酬域", no_egress=True)
    db_session.add(secret_dom)
    await db_session.flush()
    secret_ds = Dataset(
        domain_id=secret_dom.id,
        datasource_id=ds.id,
        code="hr_payroll",
        name="薪酬表",
        source_table="hr_payroll",
        no_egress=True,
    )
    db_session.add(secret_ds)
    await db_session.flush()
    db_session.add(
        Metric(
            dataset_id=secret_ds.id,
            code="bonus_pool",
            name="净营收奖金池",
            expression_sql="SUM(bonus)",
            status="certified",
            no_egress=True,
        )
    )
    # Give 'net_rev' a synthetic embedding to verify vector cosine hybrid scoring
    net_rev = (
        await db_session.execute(select(Metric).where(Metric.code == "net_rev"))
    ).scalar_one()
    net_rev.embedding = [1.0, 0.0, 0.0]
    await db_session.commit()

    # Viewer search for "净营收" returns sales metrics/golden SQLs, NEVER hr_secret
    search_v = await client.post(
        "/api/v1/semantic/search",
        json={"query": "净营收", "top_k": 10},
        headers=viewer_h,
    )
    assert search_v.status_code == 200
    data_v = search_v.json()
    assert data_v["backend"] == "portable_fallback"
    assert any(h["code"] == "net_rev" for h in data_v["hits"])
    assert not any(h["code"] == "bonus_pool" for h in data_v["hits"])

    # Admin search with query_embedding blends cosine similarity -> hybrid match_source
    search_a = await client.post(
        "/api/v1/semantic/search",
        json={"query": "收入", "query_embedding": [1.0, 0.0, 0.0], "top_k": 5},
        headers=admin_h,
    )
    assert search_a.status_code == 200
    hits_a = search_a.json()["hits"]
    net_hit = next(h for h in hits_a if h["code"] == "net_rev")
    assert net_hit["match_source"] == "hybrid"

    # Admin can see hr_secret metric with no_egress=True
    search_hr = await client.post(
        "/api/v1/semantic/search",
        json={"query": "奖金池", "top_k": 5},
        headers=admin_h,
    )
    assert any(
        h["code"] == "bonus_pool" and h["no_egress"] is True for h in search_hr.json()["hits"]
    )
