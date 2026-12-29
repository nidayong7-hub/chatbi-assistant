"""Tests for explorer/{tree,schema,preview}, audit/traces redaction, and Alembic migration."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

from app.core.config import Settings
from app.db.models import DEFAULT_TENANT_ID
from app.db.models.audit import LLMEgressAudit, QueryTrace, QueryTraceStep
from app.db.models.semantic import Dataset, Domain
from tests.access_helpers import grant_dataset_policy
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


async def test_explorer_end_to_end_with_rls_cls_and_audit_projection(
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    tmp_path: Path,
    sales_operator,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    test_settings.duckdb_storage_dir = str(tmp_path / "explorer_store")
    viewer_tok = await _login(client, "viewer", str(seeded_users["viewer"]["password"]))
    admin_tok = await _login(client, "admin", str(seeded_users["admin"]["password"]))
    viewer_headers = {"Authorization": f"Bearer {viewer_tok}"}
    admin_headers = {"Authorization": f"Bearer {admin_tok}"}

    # 1. Viewer uploads CSV with PII + region + restricted column
    csv_bytes = (
        b"id,city,region,phone,secret_note,gmv\n"
        b"1,Shanghai,east,13812345678,INTERNAL_ONLY_1,500.0\n"
        b"2,Beijing,north,13987654321,INTERNAL_ONLY_2,300.0\n"
        b"3,Hangzhou,east,13711112222,INTERNAL_ONLY_3,450.0\n"
    )

    up_resp = await client.post(
        "/api/v1/files/upload",
        files={"file": ("sales_pii.csv", csv_bytes, "text/csv")},
        data={"ttl_hours": "24"},
        headers=viewer_headers,
    )
    assert up_resp.status_code == 201
    up = up_resp.json()
    ds_id = uuid.UUID(up["datasource_id"])
    schema_name = up["schema_name"]
    table_name = up["table_name"]

    # 2. Register Dataset + RLS (region IN attr) + CLS (deny secret_note, mask phone)
    domain = (await db_session.execute(select(Domain).where(Domain.code == "sales"))).scalar_one()
    dataset = Dataset(
        domain_id=domain.id,
        datasource_id=ds_id,
        code="sales_pii",
        name="销售明细沙箱",
        source_schema=schema_name,
        source_table=table_name,
        columns_json=[
            {"name": "id"},
            {"name": "city"},
            {"name": "region"},
            {"name": "amount"},
            {"name": "phone"},
            {"name": "secret_note"},
        ],
    )
    db_session.add(dataset)
    await db_session.flush()

    await grant_dataset_policy(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        role_name="viewer",
        dataset=dataset,
        mode="by_attributes",
        filters=[("region", "region")],
        column_overrides={"phone": "mask_partial", "secret_note": "deny"},
        attributes={"region": ["east", "west"]},
        member_values={seeded_users["viewer"]["id"]: {"region": ["east"]}},
    )
    await db_session.commit()

    # 3. Explorer tree & schema show CLS status badges
    tree_resp = await client.get(
        f"/api/v1/datasources/{ds_id}/explorer/tree", headers=viewer_headers
    )
    assert tree_resp.status_code == 200
    tree = tree_resp.json()
    assert len(tree["tables"]) == 1
    # High #5: viewer receives business name + opaque dataset UUID, never physical schema/table
    assert tree["tables"][0]["id"] == str(dataset.id)
    assert tree["tables"][0]["schema"] == ""
    assert tree["tables"][0]["goldenSqls"] == []
    assert table_name not in tree_resp.text
    col_cls = {c["name"]: c["cls"] for c in tree["tables"][0]["columns"]}
    assert col_cls["phone"] == "masked"
    assert "secret_note" not in col_cls
    assert col_cls["city"] == "normal"

    schema_resp = await client.get(
        f"/api/v1/datasources/{ds_id}/explorer/tables/{schema_name}.{table_name}/schema",
        headers=viewer_headers,
    )
    assert schema_resp.status_code == 200
    schema_body = schema_resp.json()
    assert schema_body["table"] == "销售明细沙箱"
    assert table_name not in schema_resp.text

    # 4. Non-existent table returns 404
    missing_resp = await client.post(
        f"/api/v1/datasources/{ds_id}/explorer/tables/non_existent_table/preview",
        json={"limit": 10},
        headers=viewer_headers,
    )
    assert missing_resp.status_code == 404

    # 5. Explorer preview enforces RLS + CLS masking + CLS deny + writes QueryTrace
    prev_resp = await client.post(
        f"/api/v1/datasources/{ds_id}/explorer/tables/{schema_name}.{table_name}/preview",
        json={"page": 1, "limit": 1},
        headers=viewer_headers,
    )
    assert prev_resp.status_code == 200
    prev = prev_resp.json()
    assert prev["auditWritten"] is True
    assert prev["executionTrack"] == "explorer_preview"
    assert prev["guardrailStatus"] == "PASS"
    assert prev["page"] == 1
    assert prev["offset"] == 0
    assert prev["hasMore"] is True
    assert len(prev["rows"]) == 1
    assert "secret_note" not in prev["columns"]
    assert "****" in str(prev["rows"][0]["phone"])
    assert "13812345678" not in prev_resp.text
    assert "INTERNAL_ONLY" not in prev_resp.text

    # Page 2 returns the remaining authorized 'east' row deterministically
    prev_p2 = await client.post(
        f"/api/v1/datasources/{ds_id}/explorer/tables/{schema_name}.{table_name}/preview",
        json={"page": 2, "limit": 1},
        headers=viewer_headers,
    )
    assert prev_p2.status_code == 200
    p2 = prev_p2.json()
    assert p2["page"] == 2
    assert p2["offset"] == 1
    assert p2["hasMore"] is False
    assert len(p2["rows"]) == 1
    assert {prev["rows"][0]["city"], p2["rows"][0]["city"]} == {"Shanghai", "Hangzhou"}

    trace_id = prev["traceId"]

    # 6. Admin creates a separate trace containing secrets, repair steps, & LLM egress audit
    from app.modules.auth.dependencies import get_auth_service

    auth = get_auth_service(db_session, test_settings)
    principal = await auth.security_context(seeded_users["admin"]["id"])
    admin_trace = QueryTrace(
        access_stamp=principal.stamp,
        request_id="req-admin-1",
        user_id=seeded_users["admin"]["id"],  # type: ignore[arg-type]
        datasource_id=ds_id,
        question="admin secret check password=MySecretPass123 phone 13812345678",
        track="track2_sql",
        generated_sql="SELECT city FROM t",
        guarded_sql="SELECT city FROM t LIMIT 100",
        dialect="duckdb",
        guard_status="pass",
        guard_notes_json=["RLS:none"],
        execution_status="completed",
        row_count=1,
        duration_ms=25,
        llm_call_count=1,
    )
    db_session.add(admin_trace)
    await db_session.flush()
    db_session.add_all(
        [
            QueryTraceStep(
                query_trace_id=admin_trace.id,
                span_kind="LLM",
                step_order=1,
                name="LLM Planner",
                stage="plan",
                status="ok",
                duration_ms=20,
                model_name="gpt-test",
                prompt_tokens=100,
                completion_tokens=40,
                summary="Called model with Authorization: Bearer sk-1234567890abcdefghijklmnop",
                messages_json=[{"role": "SYSTEM", "content": "secret system prompt"}],
            ),
            QueryTraceStep(
                query_trace_id=admin_trace.id,
                span_kind="GUARDRAIL",
                step_order=2,
                name="Repair Attempt 1",
                stage="guardrail",
                status="repair",
                duration_ms=5,
                before_sql="SELECT * FROM t",
                after_sql="SELECT city FROM t LIMIT 100",
                error_code="CLS_WILDCARD_BLOCKED",
            ),
            QueryTraceStep(
                query_trace_id=admin_trace.id,
                span_kind="GUARDRAIL",
                step_order=3,
                name="Repair Attempt 2",
                stage="repair",
                status="repair",
                duration_ms=4,
                before_sql="SELECT city FROM t",
                after_sql="SELECT city FROM t LIMIT 100",
                attributes_json={"repair_succeeded": True},
            ),
            QueryTraceStep(
                query_trace_id=admin_trace.id,
                span_kind="DB",
                step_order=4,
                name="Execute",
                stage="execute",
                status="ok",
                duration_ms=10,
                after_sql="SELECT city FROM t LIMIT 100",
            ),
        ]
    )
    db_session.add(
        LLMEgressAudit(
            request_id="req-admin-1",
            user_id=seeded_users["admin"]["id"],  # type: ignore[arg-type]
            query_trace_id=admin_trace.id,
            provider="openai_compatible",
            model_name="gpt-test",
            dlp_level="L1",
            allowed=True,
            payload_sha256="a" * 64,
            matched_rules_json=[],
            redaction_count=1,
            prompt_tokens=100,
            completion_tokens=40,
            latency_ms=20,
        )
    )
    await db_session.commit()

    # 7. Viewer audit list: ONLY sees own traces, strictly redacted (NO SQL, NO step payloads)
    v_list = await client.get("/api/v1/audit/traces", headers=viewer_headers)
    assert v_list.status_code == 200
    v_items = v_list.json()["items"]
    assert len(v_items) == 2
    assert all(it["trace"]["generated_sql"] is None for it in v_items)
    assert all(it["trace"]["guarded_sql"] is None for it in v_items)
    assert all(it["egress_audits_summary"] == [] for it in v_items)
    assert all(it["steps"][0]["before_sql"] is None for it in v_items)
    assert all(it["steps"][0]["after_sql"] is None for it in v_items)

    # Viewer cannot read admin's trace
    v_forbidden = await client.get(f"/api/v1/audit/traces/{admin_trace.id}", headers=viewer_headers)
    assert v_forbidden.status_code == 403

    # Tenant admin (with governance:manage + trace:view_dev) sees all tenant traces with redacted secrets.
    a_list = await client.get("/api/v1/audit/traces", headers=admin_headers)
    assert a_list.status_code == 200
    assert a_list.json()["total"] == 3

    a_detail = await client.get(f"/api/v1/audit/traces/{admin_trace.id}", headers=admin_headers)
    assert a_detail.status_code == 200
    body = a_detail.json()
    assert body["trace"]["guarded_sql"] == "SELECT city FROM t LIMIT 100"
    assert len(body["egress_audits_summary"]) == 1
    assert "MySecretPass123" not in a_detail.text
    assert "13812345678" not in a_detail.text
    assert "sk-1234567890abcdefghijklmnop" not in a_detail.text
    assert body["steps"][0]["model_name"] == "gpt-test"
    # Repair history: sequential attempts; NO cross-step lookahead (explicit bool required!)
    assert len(body["repair_history"]) == 2
    assert body["repair_history"][0]["attempt"] == 1
    assert body["repair_history"][0]["succeeded"] is False
    assert body["repair_history"][1]["attempt"] == 2
    assert body["repair_history"][1]["stage"] == "repair"
    assert body["repair_history"][1]["succeeded"] is True

    # Tenant admin with governance:manage + trace:view_dev can audit viewer traces inside same tenant.
    a_prev_detail = await client.get(f"/api/v1/audit/traces/{trace_id}", headers=admin_headers)
    assert a_prev_detail.status_code == 200

    # Explorer rejects excessive offset instead of silently clamping
    over_off = await client.post(
        f"/api/v1/datasources/{ds_id}/explorer/tables/{schema_name}.{table_name}/preview",
        json={"page": 2000, "limit": 100},
        headers=viewer_headers,
    )
    assert over_off.status_code == 400
    assert over_off.json()["code"] == "OFFSET_OUT_OF_RANGE"

    # Explorer fails closed when multiple active Dataset rows match the same table
    dup_ds = Dataset(
        domain_id=domain.id,
        datasource_id=ds_id,
        code="sales_pii_dup",
        name="重复数据集",
        source_schema=schema_name,
        source_table=table_name,
    )
    db_session.add(dup_ds)
    await db_session.commit()
    ambig_resp = await client.post(
        f"/api/v1/datasources/{ds_id}/explorer/tables/{schema_name}.{table_name}/preview",
        json={"limit": 10},
        headers=viewer_headers,
    )
    assert ambig_resp.status_code == 403
    assert ambig_resp.json()["code"] == "AMBIGUOUS_DATASET"
    await db_session.delete(dup_ds)
    await db_session.commit()

    # Explorer rejects inactive / unverified / missing-expiry datasource
    from app.db.models.datasources import DataSource

    ds_row = (
        await db_session.execute(select(DataSource).where(DataSource.id == ds_id))
    ).scalar_one()
    ds_row.connection_meta_json = {
        k: v for k, v in (ds_row.connection_meta_json or {}).items() if k != "expires_at"
    }
    await db_session.commit()
    no_exp = await client.get(f"/api/v1/datasources/{ds_id}/explorer/tree", headers=viewer_headers)
    assert no_exp.status_code == 403
    assert no_exp.json()["code"] == "FILE_EXPIRED"

    # Non-admin cannot access a DuckDB datasource lacking owner_id
    meta_no_owner = dict(ds_row.connection_meta_json or {})
    meta_no_owner.pop("owner_id", None)
    ds_row.connection_meta_json = meta_no_owner
    await db_session.commit()
    no_owner = await client.get(
        f"/api/v1/datasources/{ds_id}/explorer/tree", headers=viewer_headers
    )
    assert no_owner.status_code == 403
    assert no_owner.json()["code"] == "DATASOURCE_FORBIDDEN"

    # Restore owner & expiry to test unverified / inactive checks
    ds_row.connection_meta_json = {
        **meta_no_owner,
        "owner_id": str(seeded_users["viewer"]["id"]),
        "expires_at": "2099-01-01T00:00:00+00:00",
    }
    ds_row.last_test_status = "ok_unverified"
    await db_session.commit()
    unv_resp = await client.get(
        f"/api/v1/datasources/{ds_id}/explorer/tree", headers=viewer_headers
    )
    assert unv_resp.status_code == 403
    assert unv_resp.json()["code"] == "DATASOURCE_NOT_VERIFIED"

    ds_row.last_test_status = "ok_readonly"
    ds_row.is_active = False
    await db_session.commit()
    inact_resp = await client.get(
        f"/api/v1/datasources/{ds_id}/explorer/tree", headers=viewer_headers
    )
    assert inact_resp.status_code == 403
    assert inact_resp.json()["code"] == "DATASOURCE_INACTIVE"


def test_alembic_migration_upgrade_downgrade_roundtrip(tmp_path: Path) -> None:
    db_path = tmp_path / "alembic_smoke.sqlite"
    backend_dir = Path(__file__).resolve().parent.parent
    env = dict(os.environ)
    env["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path}"
    env["APP_ENV"] = "test"

    for args in (
        ["-m", "alembic", "upgrade", "head"],
        ["-m", "alembic", "downgrade", "0001_initial_schema"],
        ["-m", "alembic", "upgrade", "head"],
    ):
        proc = subprocess.run(  # noqa: S603
            [sys.executable, *args],
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, (
            f"alembic {' '.join(args)} failed:\n{proc.stderr}\n{proc.stdout}"
        )


async def test_schemaless_dataset_requires_unique_physical_object(
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    tmp_path: Path,
    sales_operator,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    import duckdb
    from app.db.models.datasources import DataSource

    test_settings.duckdb_storage_dir = str(tmp_path)
    token = await _login(client, "viewer", str(seeded_users["viewer"]["password"]))
    headers = {"Authorization": f"Bearer {token}"}
    upload = await client.post(
        "/api/v1/files/upload",
        files={"file": ("items.csv", b"id\n1\n", "text/csv")},
        headers=headers,
    )
    assert upload.status_code == 201
    meta = upload.json()
    source = await db_session.get(DataSource, uuid.UUID(meta["datasource_id"]))
    assert source is not None
    name, schema = meta["table_name"], meta["schema_name"]
    domain = (await db_session.scalars(select(Domain).where(Domain.code == "sales"))).one()
    registration = Dataset(
        domain_id=domain.id,
        datasource_id=source.id,
        code="items",
        name="Items",
        source_table=name,
        source_schema=None,
    )
    db_session.add(registration)
    await db_session.flush()
    await grant_dataset_policy(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        role_name="viewer",
        dataset=registration,
        mode="all_rows",
    )
    await db_session.commit()

    explorer = f"/api/v1/datasources/{source.id}/explorer"
    qualified = f"{explorer}/tables/{schema}.{name}"
    assert (await client.get(f"{qualified}/schema", headers=headers)).status_code == 200
    # Create a second physical object outside the connector's configured default schema.
    with duckdb.connect(source.connection_meta_json["db_path"]) as conn:
        conn.execute("CREATE SCHEMA other")
        conn.execute(f'CREATE TABLE other."{name.upper()}" (id INT)')
    for response in [
        await client.get(f"{explorer}/tree", headers=headers),
        await client.get(f"{qualified}/schema", headers=headers),
        await client.post(f"{qualified}/preview", json={"limit": 1}, headers=headers),
        await client.get(f"{explorer}/tables/{name}/schema", headers=headers),
    ]:
        assert response.status_code == 403
        assert response.json()["code"] == "AMBIGUOUS_PHYSICAL_TABLE"

    registration.source_schema = schema
    await db_session.commit()
    assert (await client.get(f"{qualified}/schema", headers=headers)).status_code == 200
    assert (
        await client.get(f"{explorer}/tables/{name}/schema", headers=headers)
    ).status_code == 403


async def test_explorer_rls_preserves_exact_pg_dual_case_column(
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    from unittest.mock import AsyncMock, patch

    from app.db.models.datasources import DataSource
    from app.modules.datasources.connectors.base import ColumnMeta, QueryResult, TableMeta
    from app.modules.datasources.service import encrypt_credentials

    test_settings.allow_private_datasource_hosts = True
    ds_id = uuid.uuid4()
    enc, ver = encrypt_credentials(test_settings, ds_id, {"username": "ro", "password": "pw"})
    ds = DataSource(
        id=ds_id,
        name="pg_dual_case_rls",
        engine_type="postgresql",
        connection_meta_json={"host": "10.24.8.10", "port": 5432, "database": "dw"},
        credentials_encrypted=enc,
        encryption_key_version=ver,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    domain = (await db_session.scalars(select(Domain).where(Domain.code == "sales"))).one()
    dataset = Dataset(
        domain_id=domain.id,
        datasource_id=ds.id,
        code="dual_orders",
        name="Dual Case Orders",
        source_schema="public",
        source_table="orders",
        columns_json=[{"name": "id"}, {"name": "region"}, {"name": "Region"}],
        is_active=True,
    )
    db_session.add_all([ds, dataset])
    await db_session.flush()
    await grant_dataset_policy(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        role_name="viewer",
        dataset=dataset,
        mode="by_attributes",
        filters=[("region", "region"), ("Region", "region_upper")],
        attributes={"region": ["east", "west"], "region_upper": ["east", "west"]},
        member_values={
            seeded_users["viewer"]["id"]: {"region": ["east"], "region_upper": ["west"]}
        },
    )
    await db_session.commit()

    fake_table = TableMeta(
        schema_name="public",
        table_name="orders",
        table_type="table",
        columns=[
            ColumnMeta(name="id", data_type="integer", is_primary_key=True),
            ColumnMeta(name="region", data_type="text"),
            ColumnMeta(name="Region", data_type="text"),
        ],
    )
    captured_sqls: list[str] = []

    async def _fake_exec(sql: str, **_kwargs: object) -> QueryResult:
        captured_sqls.append(sql)
        return QueryResult(
            columns=["id", "region", "Region"],
            column_types=["integer", "text", "text"],
            rows=[[1, "east", "west"]],
            row_count=1,
            duration_ms=1,
        )

    token = await _login(client, "viewer", str(seeded_users["viewer"]["password"]))
    headers = {"Authorization": f"Bearer {token}"}
    with (
        patch(
            "app.modules.datasources.connectors.postgres.PostgresConnector.list_tables",
            new=AsyncMock(return_value=[fake_table]),
        ),
        patch(
            "app.modules.datasources.connectors.postgres.PostgresConnector.execute_sync",
            new=AsyncMock(side_effect=_fake_exec),
        ),
    ):
        resp = await client.post(
            f"/api/v1/datasources/{ds.id}/explorer/tables/public.orders/preview",
            json={"limit": 10},
            headers=headers,
        )
    assert resp.status_code == 200
    assert len(captured_sqls) == 1
    executed = captured_sqls[0]
    assert '"orders"."region" IN (\'east\')' in executed
    assert '"orders"."Region" IN (\'west\')' in executed
    # Must NOT have expanded unquoted 'region' into quoted "Region"='east'
    assert "\"Region\" IN ('east')" not in executed
    assert "\"Region\" = 'east'" not in executed
