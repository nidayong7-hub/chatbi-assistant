"""Comprehensive tests for M2-Step 2: dual-track NL2SQL, DLP repair, 0-LLM recompute, & SSE."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import date, datetime
from typing import Any

import pytest
from app.core.config import Settings
from app.core.crypto import CredentialCipher
from app.db.models.audit import QueryTrace, QueryTraceStep
from app.db.models.datasources import DataSource
from app.db.models.semantic import BusinessRule, Dataset, Dimension, Domain, GoldenSQL, Metric
from app.modules.chat.router import get_connector_resolver, get_llm_gateway, get_nl2sql_orchestrator
from app.modules.datasources.connectors.base import (
    AsyncJobHandle,
    AsyncJobStatus,
    ColumnMeta,
    ConnectionTestResult,
    ExplainEstimate,
    QueryResult,
    TableMeta,
)
from app.modules.llm_gateway.gateway import LLMGateway
from app.modules.llm_gateway.providers import LLMRequest, LLMResponse, MockTestProvider
from app.modules.nl2sql.compiler import SpecCompileError, compile_semantic_spec
from app.modules.nl2sql.contracts import SemanticQuerySpec
from app.modules.nl2sql.orchestrator import MAX_LLM_CALLS_PER_ASK, NL2SQLOrchestrator
from app.modules.nl2sql.prompts import build_track1_spec_messages, build_track2_sql_messages
from app.modules.nl2sql.summarizer import generate_local_summary, recommend_chart_spec
from app.modules.nl2sql.value_linker import link_filter_values
from app.modules.query_guard import UserSecurityContext
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.access_helpers import grant_dataset_policy


class _InMemorySQLiteConnector:
    """Deterministic read-only connector backed by an in-memory SQLite table."""

    def __init__(self, conn: sqlite3.Connection, *, fail_once_msg: str | None = None) -> None:
        self._conn = conn
        self._fail_once_msg = fail_once_msg
        self.executed_sqls: list[str] = []

    @property
    def dialect(self) -> str:
        return "sqlite"

    async def test_connection(self) -> ConnectionTestResult:
        return ConnectionTestResult(ok=True, latency_ms=1, is_read_only_verified=True)

    async def list_tables(self, schema: str | None = None) -> list[TableMeta]:
        return []

    async def explain_query(
        self, sql: str, params: dict[str, Any] | None = None
    ) -> ExplainEstimate:
        return ExplainEstimate(supported=True, recommend_async=False)

    async def execute_sync(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_seconds: int = 30,
        max_rows: int = 1000,
    ) -> QueryResult:
        self.executed_sqls.append(sql)
        if self._fail_once_msg is not None:
            msg = self._fail_once_msg
            self._fail_once_msg = None
            raise RuntimeError(msg)
        cur = self._conn.execute(sql)
        cols = [d[0] for d in (cur.description or [])]
        raw_rows = cur.fetchmany(max_rows + 1)
        truncated = len(raw_rows) > max_rows
        rows = [list(r) for r in raw_rows[:max_rows]]
        return QueryResult(
            columns=cols,
            column_types=[
                "text" if isinstance(v, str) else "numeric" for v in (rows[0] if rows else [])
            ],
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            duration_ms=4,
        )

    async def submit_async(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_seconds: int = 300,
        max_rows: int = 10000,
    ) -> AsyncJobHandle:
        return AsyncJobHandle(
            job_id="job-test-1", datasource_id="ds-1", submitted_at=datetime.now()
        )

    async def poll_async(self, handle: AsyncJobHandle) -> AsyncJobStatus:
        return AsyncJobStatus(job_id=handle.job_id, state="succeeded", updated_at=datetime.now())

    async def fetch_async_result(
        self, handle: AsyncJobHandle, *, max_rows: int = 10000
    ) -> QueryResult:
        return QueryResult(columns=[], rows=[], row_count=0, truncated=False, duration_ms=0)

    async def cancel_async(self, handle: AsyncJobHandle) -> bool:
        return True


def _build_sales_sqlite() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE dws_sales_orders (
            order_id TEXT,
            pay_date TEXT,
            region TEXT,
            city TEXT,
            category TEXT,
            order_status TEXT,
            gmv_amount REAL,
            refund_amount REAL,
            customer_phone TEXT
        )
        """
    )
    conn.executemany(
        "INSERT INTO dws_sales_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("O1", "2026-11-10", "east", "上海", "电子", "paid", 500.0, 50.0, "13800138001"),
            ("O2", "2026-11-12", "east", "杭州", "服饰", "paid", 300.0, 20.0, "13800138002"),
            ("O3", "2026-11-15", "south", "深圳", "电子", "paid", 800.0, 0.0, "13800138003"),
            ("O4", "2026-11-18", "east", "上海", "服饰", "test", 999.0, 0.0, "13800138004"),
            ("O5", "2026-11-20", "east", "=SUM(1,2)", "电子", "paid", 200.0, 10.0, "13800138005"),
        ],
    )
    conn.commit()
    return conn


async def _login(client: AsyncClient, username: str, password: str) -> str:
    resp = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _parse_sse(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for frame in raw_text.split("\n\n"):
        frame = frame.strip()
        if not frame:
            continue
        evt_name = ""
        data_str = ""
        for line in frame.splitlines():
            if line.startswith("event:"):
                evt_name = line[6:].strip()
            elif line.startswith("data:"):
                data_str = line[5:].strip()
        if evt_name and data_str:
            events.append({"event": evt_name, "data": json.loads(data_str)})
    return events


async def _seed_sales_semantic(
    db_session: AsyncSession,
    test_settings: Settings,
    *,
    sales_domain_id: uuid.UUID,
    no_egress: bool = False,
) -> dict[str, Any]:
    ds_id = uuid.uuid4()
    cipher = CredentialCipher(test_settings.get_credentials_key_bytes(), version="v1")
    enc = cipher.encrypt(
        json.dumps({"username": "ro", "password": "secret"}), aad=f"datasource:{ds_id}"
    )
    datasource = DataSource(
        id=ds_id,
        name="sales_sqlite_test",
        engine_type="sqlite",
        connection_meta_json={"host": "local", "database": "sales"},
        credentials_encrypted=enc,
        encryption_key_version="v1",
        is_read_only=True,
        is_active=True,
        default_timeout_seconds=30,
        max_rows=1000,
        last_test_status="ok_readonly",
    )
    db_session.add(datasource)
    await db_session.flush()

    domain = await db_session.get(Domain, sales_domain_id)
    assert domain is not None
    domain.no_egress = no_egress

    dataset = Dataset(
        domain_id=domain.id,
        datasource_id=datasource.id,
        code="dws_sales_orders",
        name="销售订单宽表",
        description="按日汇总的订单金额与城市维度",
        source_schema=None,
        source_table="dws_sales_orders",
        default_time_column="pay_date",
        allow_track2_sql=True,
        egress_dlp_level="L1",
        no_egress=no_egress,
        columns_json=[
            {"name": "order_id", "type": "varchar", "role": "key"},
            {"name": "pay_date", "type": "date", "role": "time"},
            {"name": "region", "type": "varchar", "role": "dimension"},
            {"name": "city", "type": "varchar", "role": "dimension"},
            {"name": "category", "type": "varchar", "role": "dimension"},
            {"name": "order_status", "type": "varchar", "role": "dimension"},
            {"name": "gmv_amount", "type": "decimal", "role": "measure"},
            {"name": "refund_amount", "type": "decimal", "role": "measure"},
            {"name": "customer_phone", "type": "varchar", "role": "pii"},
        ],
        is_active=True,
    )
    db_session.add(dataset)
    await db_session.flush()

    m_gmv = Metric(
        dataset_id=dataset.id,
        code="gmv",
        name="GMV成交额",
        description="有效支付订单税前成交额",
        expression_sql="SUM(gmv_amount)",
        agg_type="sum",
        unit="元",
        status="certified",
        version="v2.1",
        synonyms_json=["成交额", "销售额"],
    )
    m_net = Metric(
        dataset_id=dataset.id,
        code="net_rev",
        name="净营收",
        description="扣除退款后的实际营收",
        expression_sql="SUM(gmv_amount - refund_amount)",
        agg_type="sum",
        unit="元",
        status="certified",
        version="v2.0",
        synonyms_json=["净销售额", "实际营收"],
    )
    d_city = Dimension(
        dataset_id=dataset.id,
        code="city",
        name="城市",
        column_expr="city",
        data_type="string",
        synonyms_json=["城市名"],
    )
    d_region = Dimension(
        dataset_id=dataset.id,
        code="region",
        name="大区",
        column_expr="region",
        data_type="string",
    )
    d_pay_date = Dimension(
        dataset_id=dataset.id,
        code="pay_date",
        name="支付日期",
        column_expr="pay_date",
        data_type="date",
        is_time_dimension=True,
    )
    rule_br001 = BusinessRule(
        domain_id=domain.id,
        dataset_id=dataset.id,
        code="BR-001",
        title="剔除测试订单",
        rule_text="默认排除 test 状态订单",
        rule_type="default_filter",
        sql_expr="order_status != 'test'",
        priority=10,
        is_active=True,
    )
    gs = GoldenSQL(
        dataset_id=dataset.id,
        code="GS-001",
        question="各城市GMV",
        dialect="sqlite",
        sql_text=(
            "SELECT city, SUM(gmv_amount) AS gmv FROM dws_sales_orders "
            "WHERE order_status != 'test' GROUP BY city LIMIT 100"
        ),
        metric_codes_json=["gmv"],
        is_verified=True,
        status="verified",
    )
    db_session.add_all([m_gmv, m_net, d_city, d_region, d_pay_date, rule_br001, gs])
    await db_session.flush()
    from app.db.models import DEFAULT_TENANT_ID, User
    from sqlalchemy import select

    viewer_u = (
        await db_session.execute(select(User).where(User.username == "viewer"))
    ).scalar_one_or_none()
    member_map = {viewer_u.id: {"region": ["east"]}} if viewer_u else {}
    await grant_dataset_policy(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        role_name="viewer",
        dataset=dataset,
        mode="by_attributes",
        filters=[("region", "region")],
        column_overrides={"customer_phone": "mask_partial"},
        attributes={"region": ["east", "south", "north", "west"]},
        member_values=member_map,
    )
    await grant_dataset_policy(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        role_name="admin",
        dataset=dataset,
        mode="all_rows",
        column_overrides={"customer_phone": "mask_partial"},
    )
    await db_session.commit()
    return {"domain": domain, "dataset": dataset, "datasource": datasource}


# ---------------------------------------------------------------------------
# 1. Deterministic Compiler & Summarizer unit tests
# ---------------------------------------------------------------------------
def test_compile_semantic_spec_and_dialects() -> None:
    ds = Dataset(
        id=uuid.uuid4(),
        domain_id=uuid.uuid4(),
        datasource_id=uuid.uuid4(),
        code="orders",
        name="Orders",
        source_schema="dw_sales",
        source_table="dws_sales_orders",
        default_time_column="pay_date",
        columns_json=[
            {"name": "pay_date"},
            {"name": "city"},
            {"name": "order_status"},
            {"name": "gmv_amount"},
            {"name": "refund_amount"},
        ],
    )
    metrics = [
        Metric(
            dataset_id=ds.id,
            code="net_rev",
            name="净营收",
            expression_sql="SUM(gmv_amount - refund_amount)",
            is_active=True,
        )
    ]
    dims = [
        Dimension(dataset_id=ds.id, code="city", name="城市", column_expr="city", is_active=True),
        Dimension(
            dataset_id=ds.id,
            code="pay_date",
            name="支付日期",
            column_expr="pay_date",
            is_time_dimension=True,
            is_active=True,
        ),
    ]
    rules = [
        BusinessRule(
            domain_id=ds.domain_id,
            dataset_id=ds.id,
            code="BR-001",
            title="排除测试单",
            rule_text="exclude test",
            rule_type="default_filter",
            sql_expr="order_status != 'test'",
            priority=1,
            is_active=True,
        )
    ]
    spec = SemanticQuerySpec.model_validate(
        {
            "dataset": "orders",
            "metrics": ["net_rev"],
            "dimensions": ["city"],
            "filters": [{"field": "order_status", "op": "in", "value": ["paid"]}],
            "time_range": {"column": "pay_date", "relative": "last_month"},
            "order_by": [{"field": "net_rev", "direction": "desc"}],
            "limit": 50,
        }
    )
    res_pg = compile_semantic_spec(
        spec,
        dataset=ds,
        metrics=metrics,
        dimensions=dims,
        business_rules=rules,
        dialect="postgres",
        today=date(2026, 12, 15),
    )
    assert "dw_sales.dws_sales_orders" in res_pg.sql
    assert "SUM(gmv_amount - refund_amount) AS net_rev" in res_pg.sql
    assert "order_status <> 'test'" in res_pg.sql or "order_status != 'test'" in res_pg.sql
    assert "2026-11-01" in res_pg.sql and "2026-12-01" in res_pg.sql
    assert "< '2026-12-01'" in res_pg.sql
    assert res_pg.applied_rule_codes == ["BR-001"]

    res_sqlite = compile_semantic_spec(
        spec,
        dataset=ds,
        metrics=metrics,
        dimensions=dims,
        business_rules=rules,
        dialect="sqlite",
        today=date(2026, 12, 15),
    )
    assert "LIMIT 50" in res_sqlite.sql

    # Unknown metric fails closed
    bad_spec = SemanticQuerySpec(
        dataset="orders", metrics=["nonexistent_metric"], dimensions=["city"]
    )
    with pytest.raises(SpecCompileError):
        compile_semantic_spec(
            bad_spec, dataset=ds, metrics=metrics, dimensions=dims, dialect="postgres"
        )


def test_chart_spec_and_local_summary() -> None:
    kpi = recommend_chart_spec(columns=["gmv"], column_types=["numeric"], rows=[[1200.5]])
    assert kpi.chart_type == "kpi"

    line = recommend_chart_spec(
        columns=["pay_date", "gmv"],
        column_types=["date", "numeric"],
        rows=[["2026-11-01", 100], ["2026-11-02", 200]],
    )
    assert line.chart_type == "line"

    bar = recommend_chart_spec(
        columns=["city", "gmv"],
        column_types=["text", "numeric"],
        rows=[["上海", 500], ["杭州", 300], ["南京", 200]],
    )
    assert bar.chart_type == "bar"

    summary = generate_local_summary(
        question="各城市GMV",
        columns=["city", "gmv"],
        rows=[["上海", 500], ["杭州", 300]],
        metric_names=["GMV成交额"],
        rls_applied=["region_scope"],
        truncated=True,
    )
    assert "上海" in summary and "800" in summary and "本地规则摘要" in summary


# ---------------------------------------------------------------------------
# 2. End-to-end SSE Track 1 + Trace Steps + RBAC projection + 0-LLM Recompute
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_track1_sse_end_to_end_and_rbac_projection(
    sales_operator,
    test_app: FastAPI,
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    await _seed_sales_semantic(
        db_session,
        test_settings,
        sales_domain_id=seeded_users["viewer"]["domain_id"],  # type: ignore[arg-type]
    )
    sqlite_conn = _build_sales_sqlite()
    connector = _InMemorySQLiteConnector(sqlite_conn)

    mock_provider = MockTestProvider(
        handler=lambda req: LLMResponse(
            provider="mock",
            model="gpt-4o-mini",
            content=json.dumps(
                {
                    "dataset": "dws_sales_orders",
                    "metrics": ["gmv"],
                    "dimensions": ["city"],
                    "filters": [],
                    "order_by": [{"field": "gmv", "direction": "desc"}],
                    "limit": 10,
                }
            ),
            parsed_json={
                "dataset": "dws_sales_orders",
                "metrics": ["gmv"],
                "dimensions": ["city"],
                "filters": [],
                "order_by": [{"field": "gmv", "direction": "desc"}],
                "limit": 10,
            },
            prompt_tokens=120,
            completion_tokens=45,
            latency_ms=15,
            ttft_ms=6,
        )
    )

    test_app.dependency_overrides[get_connector_resolver] = lambda: lambda _ds: connector

    def _override_orch() -> NL2SQLOrchestrator:
        gw = LLMGateway(
            settings=test_settings, session=db_session, provider=mock_provider, auto_commit=False
        )
        return NL2SQLOrchestrator(
            session=db_session,
            connector_resolver=lambda _ds: connector,
            llm_gateway=gw,
            llm_configured=True,
            sql_model="gpt-4o-mini",
        )

    test_app.dependency_overrides[get_nl2sql_orchestrator] = _override_orch

    # Viewer query: RLS region='east' MUST be injected; NO sql_preview/spec exposed in SSE!
    viewer_token = await _login(client, "viewer", "ViewerPass!2026")
    resp = await client.post(
        "/api/v1/chat/ask",
        headers={"Authorization": f"Bearer {viewer_token}"},
        json={"domain": "sales", "question": "查询各城市GMV成交额"},
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]
    assert "\n\n" in resp.text

    evts = _parse_sse(resp.text)
    evt_names = [e["event"] for e in evts]
    assert "stage" in evt_names
    assert "step_trace" in evt_names
    assert "interpretation" in evt_names
    assert "result" in evt_names
    assert "summary" in evt_names
    assert evt_names[-1] == "done"

    interp = next(e["data"] for e in evts if e["event"] == "interpretation")
    assert interp["sql_preview"] is None
    assert interp["spec"] is None

    res_evt = next(e["data"] for e in evts if e["event"] == "result")
    assert res_evt["chart_spec"]["chart_type"] == "bar"
    # Only east region & non-test orders returned (NOT 深圳:800 or test:999!)
    returned_cities = {r[0]: r[1] for r in res_evt["rows"]}
    assert "深圳" not in returned_cities
    assert returned_cities["上海"] == 500.0
    assert returned_cities["杭州"] == 300.0

    # Verify NO raw detail rows ever left via LLMGateway
    assert len(mock_provider.recorded_requests) == 1
    sent_payload = json.dumps(mock_provider.recorded_requests[0].messages, ensure_ascii=False)
    assert "13800138001" not in sent_payload
    assert "O1" not in sent_payload

    done_evt = next(e["data"] for e in evts if e["event"] == "done")
    assert done_evt["status"] == "completed"
    trace_id = uuid.UUID(done_evt["query_trace_id"])

    # Verify Langfuse-style QueryTraceStep persistence
    steps = list(
        (
            await db_session.execute(
                select(QueryTraceStep)
                .where(QueryTraceStep.query_trace_id == trace_id)
                .order_by(QueryTraceStep.step_order.asc())
            )
        )
        .scalars()
        .all()
    )
    kinds = {s.span_kind for s in steps}
    assert {"CHAIN", "RETRIEVER", "LLM", "GUARDRAIL", "DB"}.issubset(kinds)
    llm_step = next(s for s in steps if s.span_kind == "LLM")
    assert llm_step.model_name == "gpt-4o-mini"
    assert llm_step.ttft_ms is not None and llm_step.ttft_ms > 0
    assert llm_step.prompt_tokens == 120
    assert llm_step.cost_usd is not None and llm_step.cost_usd > 0

    # Tenant admin can audit all traces inside their own tenant (with dev projection).
    admin_token = await _login(client, "admin", "AdminPass!2026")
    audit_admin = await client.get(
        f"/api/v1/audit/traces/{trace_id}",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert audit_admin.status_code == 200
    assert audit_admin.json()["trace"]["guarded_sql"] is not None

    # Viewer sees redacted trace projection
    audit_viewer = await client.get(
        f"/api/v1/audit/traces/{trace_id}",
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    assert audit_viewer.status_code == 200
    assert audit_viewer.json()["trace"]["guarded_sql"] is None

    # ------------------------------------------------------------------
    # Verify 0-LLM /api/v1/chat/recompute
    # ------------------------------------------------------------------
    mock_provider.recorded_requests.clear()
    recomp_resp = await client.post(
        "/api/v1/chat/recompute",
        headers={"Authorization": f"Bearer {viewer_token}"},
        json={
            "dataset": "dws_sales_orders",
            "metrics": ["net_rev"],
            "dimensions": ["city"],
            "filters": [],
            "order_by": [{"field": "net_rev", "direction": "desc"}],
            "limit": 50,
        },
    )
    assert recomp_resp.status_code == 200
    recomp = recomp_resp.json()
    assert recomp["llm_call_count"] == 0
    assert recomp["is_recompute"] is True
    assert len(mock_provider.recorded_requests) == 0  # STRICTLY 0 LLM calls!
    recomp_trace = await db_session.get(QueryTrace, uuid.UUID(recomp["query_trace_id"]))
    assert recomp_trace is not None
    assert recomp_trace.is_recompute is True
    assert recomp_trace.llm_call_count == 0
    recomp_map = {r["name"]: r["val"] for r in recomp["rows"]}
    assert "深圳" not in recomp_map  # RLS still enforced on recompute!
    assert recomp_map["上海"] == 450.0  # 500 - 50


# ---------------------------------------------------------------------------
# 3. Clarification, Track 2 Guardrail Block, & Controlled DLP Self-Repair
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_clarification_track2_block_and_dlp_repair(
    sales_operator,
    test_app: FastAPI,
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    await _seed_sales_semantic(
        db_session,
        test_settings,
        sales_domain_id=seeded_users["viewer"]["domain_id"],  # type: ignore[arg-type]
    )
    sqlite_conn = _build_sales_sqlite()
    connector = _InMemorySQLiteConnector(sqlite_conn)
    test_app.dependency_overrides[get_connector_resolver] = lambda: lambda _ds: connector

    # A. Ambiguous revenue question -> clarification card
    admin_token = await _login(client, "admin", "AdminPass!2026")
    clar_resp = await client.post(
        "/api/v1/chat/ask",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"domain": "sales", "question": "查询上月华东销售额"},
    )
    assert clar_resp.status_code == 200
    clar_evts = _parse_sse(clar_resp.text)
    assert any(e["event"] == "clarification" for e in clar_evts)
    assert clar_evts[-1]["data"]["status"] == "clarification_required"
    clar_card = next(e["data"] for e in clar_evts if e["event"] == "clarification")
    assert len(clar_card["options"]) == 2

    # B. Track 2 DDL injection -> hard blocked immediately, 0 repair retries
    ddl_provider = MockTestProvider(
        handler=lambda _req: LLMResponse(
            provider="mock",
            model="gpt-4o-mini",
            content='{"sql": "DROP TABLE dws_sales_orders", "explanation": "bad"}',
            parsed_json={"sql": "DROP TABLE dws_sales_orders", "explanation": "bad"},
            prompt_tokens=30,
            completion_tokens=15,
            latency_ms=5,
        )
    )

    def _ddl_orch() -> NL2SQLOrchestrator:
        gw = LLMGateway(
            settings=test_settings, session=db_session, provider=ddl_provider, auto_commit=False
        )
        return NL2SQLOrchestrator(
            session=db_session,
            connector_resolver=lambda _ds: connector,
            llm_gateway=gw,
            llm_configured=True,
        )

    test_app.dependency_overrides[get_nl2sql_orchestrator] = _ddl_orch
    blk_resp = await client.post(
        "/api/v1/chat/ask",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "domain": "sales",
            "question": "查看订单明细",
            "track": "track2_sql",
            "clarification_selected": True,
        },
    )
    blk_evts = _parse_sse(blk_resp.text)
    assert any(e["event"] == "error" for e in blk_evts)
    assert blk_evts[-1]["data"]["status"] == "failed"
    assert len(ddl_provider.recorded_requests) == 1  # No repair retry on hard security block!

    # C. Track 2 recoverable error -> controlled self-repair via LLMGateway (no raw stack leaked!)
    repair_calls = {"n": 0}
    raw_secret_stack = (
        "Traceback (most recent call last):\n"
        '  File "db.py", line 99, in exec\n'
        "sqlite3.OperationalError: no such column: bad_col"
    )
    repair_connector = _InMemorySQLiteConnector(sqlite_conn, fail_once_msg=raw_secret_stack)

    def _repair_handler(req: LLMRequest) -> LLMResponse:
        repair_calls["n"] += 1
        if repair_calls["n"] == 1:
            first_sql = "SELECT city, SUM(gmv_amount) AS gmv FROM dws_sales_orders GROUP BY city"
            payload1 = {"sql": first_sql, "explanation": "first try"}
            return LLMResponse(
                provider="mock",
                model="gpt-4o-mini",
                content=json.dumps(payload1),
                parsed_json=payload1,
                prompt_tokens=60,
                completion_tokens=20,
                latency_ms=10,
            )
        # Ensure raw traceback NEVER reached the LLM!
        full_prompt = json.dumps(req.messages, ensure_ascii=False)
        assert "Traceback" not in full_prompt
        assert "sqlite3.OperationalError" not in full_prompt
        fixed_sql = (
            "SELECT city, SUM(gmv_amount) AS gmv FROM dws_sales_orders GROUP BY city LIMIT 10"
        )
        payload2 = {"sql": fixed_sql, "explanation": "repaired"}
        return LLMResponse(
            provider="mock",
            model="gpt-4o-mini",
            content=json.dumps(payload2),
            parsed_json=payload2,
            prompt_tokens=70,
            completion_tokens=25,
            latency_ms=10,
        )

    repair_provider = MockTestProvider(handler=_repair_handler)

    def _rep_orch() -> NL2SQLOrchestrator:
        gw = LLMGateway(
            settings=test_settings, session=db_session, provider=repair_provider, auto_commit=False
        )
        return NL2SQLOrchestrator(
            session=db_session,
            connector_resolver=lambda _ds: repair_connector,
            llm_gateway=gw,
            llm_configured=True,
        )

    test_app.dependency_overrides[get_nl2sql_orchestrator] = _rep_orch
    rep_resp = await client.post(
        "/api/v1/chat/ask",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "domain": "sales",
            "question": "查看各城市明细汇总",
            "track": "track2_sql",
            "clarification_selected": True,
        },
    )
    rep_evts = _parse_sse(rep_resp.text)
    assert rep_evts[-1]["data"]["status"] == "completed"
    assert repair_calls["n"] == 2
    rep_trace_id = uuid.UUID(rep_evts[-1]["data"]["query_trace_id"])
    audit_rep = await client.get(
        f"/api/v1/audit/traces/{rep_trace_id}",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert len(audit_rep.json()["repair_history"]) >= 1
    assert len(audit_rep.json()["egress_audits_summary"]) == 2


# ---------------------------------------------------------------------------
# 4. Session CRUD, Ownership, Feedback, & Formula-Safe CSV/JSON Export
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_session_crud_feedback_and_safe_export(
    sales_operator,
    test_app: FastAPI,
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    await _seed_sales_semantic(
        db_session,
        test_settings,
        sales_domain_id=seeded_users["viewer"]["domain_id"],  # type: ignore[arg-type]
    )
    sqlite_conn = _build_sales_sqlite()
    connector = _InMemorySQLiteConnector(sqlite_conn)
    test_app.dependency_overrides[get_connector_resolver] = lambda: lambda _ds: connector
    test_app.dependency_overrides[get_llm_gateway] = lambda: None
    test_app.dependency_overrides[get_nl2sql_orchestrator] = lambda: NL2SQLOrchestrator(
        session=db_session,
        connector_resolver=lambda _ds: connector,
        llm_gateway=None,
        llm_configured=False,
    )

    viewer_token = await _login(client, "viewer", "ViewerPass!2026")
    headers = {"Authorization": f"Bearer {viewer_token}"}

    # Create session
    s_resp = await client.post(
        "/api/v1/chat/sessions", headers=headers, json={"title": "测试会话", "domain": "sales"}
    )
    assert s_resp.status_code == 201
    session_id = s_resp.json()["id"]

    # List & rename
    list_resp = await client.get("/api/v1/chat/sessions", headers=headers)
    assert any(s["id"] == session_id for s in list_resp.json())
    patch_resp = await client.patch(
        f"/api/v1/chat/sessions/{session_id}", headers=headers, json={"title": "重命名会话"}
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["title"] == "重命名会话"

    # Ask inside session (offline local fallback, 0 LLM calls)
    ask_resp = await client.post(
        f"/api/v1/chat/sessions/{session_id}/ask",
        headers=headers,
        json={"domain": "sales", "question": "查询各城市GMV", "clarification_selected": True},
    )
    assert ask_resp.status_code == 200
    evts = _parse_sse(ask_resp.text)
    assert evts[-1]["data"]["status"] == "completed"

    # List messages
    msgs_resp = await client.get(f"/api/v1/chat/sessions/{session_id}/messages", headers=headers)
    assert msgs_resp.status_code == 200
    msgs = msgs_resp.json()
    assert len(msgs) == 2
    assistant_msg = next(m for m in msgs if m["role"] == "assistant")
    msg_id = assistant_msg["id"]
    # Non-dev viewer must NOT see guarded_sql/spec in message metadata
    assert "guarded_sql" not in assistant_msg["metadata_json"]

    # Viewer has can_export=False by default -> 403 OPERATION_FORBIDDEN.
    assert (
        await client.get(f"/api/v1/chat/messages/{msg_id}/export?format=csv", headers=headers)
    ).status_code == 403
    assert (
        await client.get(f"/api/v1/chat/messages/{msg_id}/export?format=json", headers=headers)
    ).status_code == 403

    # Feedback downvote & update to upvote
    fb1 = await client.post(
        f"/api/v1/chat/messages/{msg_id}/feedback",
        headers=headers,
        json={"rating": -1, "reason_code": "metric_mismatch", "comment": "口径不对"},
    )
    assert fb1.status_code == 201
    assert fb1.json()["rating"] == -1
    fb2 = await client.post(
        f"/api/v1/chat/messages/{msg_id}/feedback",
        headers=headers,
        json={"rating": 1, "comment": "已确认正确"},
    )
    assert fb2.status_code == 201
    assert fb2.json()["id"] == fb1.json()["id"]
    assert fb2.json()["rating"] == 1

    # Delete session
    del_resp = await client.delete(f"/api/v1/chat/sessions/{session_id}", headers=headers)
    assert del_resp.status_code == 200
    assert del_resp.json()["ok"] is True


# ---------------------------------------------------------------------------
# 5. no_egress domain enforces 0 outbound LLM calls even when LLM configured
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_no_egress_domain_never_calls_llm(
    sales_operator,
    test_app: FastAPI,
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    await _seed_sales_semantic(
        db_session,
        test_settings,
        sales_domain_id=seeded_users["viewer"]["domain_id"],  # type: ignore[arg-type]
        no_egress=True,
    )
    sqlite_conn = _build_sales_sqlite()
    connector = _InMemorySQLiteConnector(sqlite_conn)
    provider = MockTestProvider()
    test_app.dependency_overrides[get_connector_resolver] = lambda: lambda _ds: connector
    test_app.dependency_overrides[get_nl2sql_orchestrator] = lambda: NL2SQLOrchestrator(
        session=db_session,
        connector_resolver=lambda _ds: connector,
        llm_gateway=LLMGateway(
            settings=test_settings, session=db_session, provider=provider, auto_commit=False
        ),
        llm_configured=True,
    )

    admin_token = await _login(client, "admin", "AdminPass!2026")
    resp = await client.post(
        "/api/v1/chat/ask",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"domain": "sales", "question": "查询各城市GMV", "clarification_selected": True},
    )
    assert resp.status_code == 200
    evts = _parse_sse(resp.text)
    assert evts[-1]["data"]["status"] == "completed"
    assert len(provider.recorded_requests) == 0
    summary = next(e["data"] for e in evts if e["event"] == "summary")
    assert "已禁用外部 AI" in summary["content"]


# ---------------------------------------------------------------------------
# 6. Regression tests for PR #5 review findings (6 High + 6 Medium + 2 QA)
# ---------------------------------------------------------------------------
def test_compiler_datetime_open_interval_and_quarter_grouping() -> None:
    ds = Dataset(
        id=uuid.uuid4(),
        domain_id=uuid.uuid4(),
        datasource_id=uuid.uuid4(),
        code="orders",
        name="Orders",
        source_schema="dw_sales",
        source_table="dws_sales_orders",
        default_time_column="pay_date",
        columns_json=[{"name": "pay_date"}, {"name": "gmv_amount"}],
    )
    metrics = [
        Metric(
            dataset_id=ds.id,
            code="gmv",
            name="GMV",
            expression_sql="SUM(gmv_amount)",
            is_active=True,
        )
    ]
    dims = [
        Dimension(
            dataset_id=ds.id,
            code="pay_date",
            name="支付日期",
            column_expr="pay_date",
            is_time_dimension=True,
            is_active=True,
        )
    ]

    # Same-day datetime range 09:00:00 - 12:00:00 MUST preserve HH:MM:SS
    dt_spec = SemanticQuerySpec.model_validate(
        {
            "dataset": "orders",
            "metrics": ["gmv"],
            "dimensions": ["pay_date"],
            "time_range": {
                "column": "pay_date",
                "start": "2026-11-10T09:00:00",
                "end": "2026-11-10T12:00:00",
                "granularity": "hour",
            },
            "limit": 50,
        }
    )
    dt_pg = compile_semantic_spec(dt_spec, dataset=ds, metrics=metrics, dimensions=dims)
    assert "2026-11-10 09:00:00" in dt_pg.sql
    assert "2026-11-10 12:00:00" in dt_pg.sql

    # Whole-day date range MUST use half-open < next day
    day_spec = SemanticQuerySpec.model_validate(
        {
            "dataset": "orders",
            "metrics": ["gmv"],
            "dimensions": ["pay_date"],
            "time_range": {
                "column": "pay_date",
                "start": "2026-11-10",
                "end": "2026-11-10",
                "granularity": "quarter",
            },
            "limit": 50,
        }
    )
    q_sqlite = compile_semantic_spec(
        day_spec, dataset=ds, metrics=metrics, dimensions=dims, dialect="sqlite"
    )
    assert ">= '2026-11-10'" in q_sqlite.sql
    assert "< '2026-11-11'" in q_sqlite.sql
    assert "'-Q'" in q_sqlite.sql
    assert "%Y-%m-01" not in q_sqlite.sql

    q_mysql = compile_semantic_spec(
        day_spec, dataset=ds, metrics=metrics, dimensions=dims, dialect="mysql"
    )
    assert "QUARTER(" in q_mysql.sql
    assert "YEAR(" in q_mysql.sql
    assert "%Y-%m-01" not in q_mysql.sql


def test_summarizer_ignores_store_id_and_uses_metric_alias() -> None:
    s1 = generate_local_summary(
        question="各门店GMV",
        columns=["store_id", "city", "gmv"],
        rows=[[101, "上海", 500], [102, "杭州", 300]],
        metric_names=["GMV成交额"],
        metric_columns=["gmv"],
        dimension_columns=["city"],
    )
    assert "800" in s1
    assert "203" not in s1

    # When metric_columns doesn't match, must NOT fall back to summing store_id
    s2 = generate_local_summary(
        question="各门店指标",
        columns=["store_id", "city"],
        rows=[[101, "上海"], [102, "杭州"]],
        metric_names=["未知指标"],
        metric_columns=["missing_metric"],
    )
    assert "203" not in s2

    # Even without metric_columns, ID-like columns are skipped
    s3 = generate_local_summary(
        question="各门店GMV",
        columns=["store_id", "gmv_amount"],
        rows=[[101, 500], [102, 300]],
    )
    assert "800" in s3
    assert "203" not in s3


def test_estimate_cost_usd_matches_gpt4o_mini_rate() -> None:
    from app.modules.nl2sql.orchestrator import estimate_cost_usd

    assert estimate_cost_usd("gpt-4o-mini", 1000, 1000) == pytest.approx(0.00075, abs=1e-6)
    assert estimate_cost_usd("gpt-4o", 1000, 1000) == pytest.approx(0.02, abs=1e-6)


@pytest.mark.asyncio
async def test_local_fallback_does_not_drop_filter_time_or_detail_intent(
    sales_operator,
    test_app: FastAPI,
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    await _seed_sales_semantic(
        db_session,
        test_settings,
        sales_domain_id=seeded_users["viewer"]["domain_id"],  # type: ignore[arg-type]
    )
    sqlite_conn = _build_sales_sqlite()
    connector = _InMemorySQLiteConnector(sqlite_conn)
    test_app.dependency_overrides[get_connector_resolver] = lambda: lambda _ds: connector
    test_app.dependency_overrides[get_llm_gateway] = lambda: None
    test_app.dependency_overrides[get_nl2sql_orchestrator] = lambda: NL2SQLOrchestrator(
        session=db_session,
        connector_resolver=lambda _ds: connector,
        llm_gateway=None,
        llm_configured=False,
    )

    admin_token = await _login(client, "admin", "AdminPass!2026")
    resp = await client.post(
        "/api/v1/chat/ask",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"domain": "sales", "question": "只看上海今天GMV明细"},
    )
    assert resp.status_code == 200
    evts = _parse_sse(resp.text)
    assert any(e["event"] == "clarification" for e in evts)
    assert evts[-1]["data"]["status"] == "clarification_required"
    assert len(connector.executed_sqls) == 0


@pytest.mark.asyncio
async def test_export_250_rows_not_silently_truncated_and_session_dataset_id(
    sales_operator,
    test_app: FastAPI,
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    seeded = await _seed_sales_semantic(
        db_session,
        test_settings,
        sales_domain_id=seeded_users["viewer"]["domain_id"],  # type: ignore[arg-type]
    )
    ds_id = str(seeded["dataset"].id)

    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE dws_sales_orders (
            order_id TEXT, pay_date TEXT, region TEXT, city TEXT,
            category TEXT, order_status TEXT, gmv_amount REAL, refund_amount REAL
        )
        """
    )
    conn.executemany(
        "INSERT INTO dws_sales_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (f"O{i}", "2026-11-10", "east", f"City_{i:03d}", "电子", "paid", float(i + 1), 0.0)
            for i in range(250)
        ],
    )
    conn.commit()
    connector = _InMemorySQLiteConnector(conn)

    mock_provider = MockTestProvider(
        handler=lambda _req: LLMResponse(
            provider="mock",
            model="gpt-4o-mini",
            content=json.dumps(
                {
                    "dataset": "dws_sales_orders",
                    "metrics": ["gmv"],
                    "dimensions": ["city"],
                    "filters": [],
                    "order_by": [{"field": "gmv", "direction": "desc"}],
                    "limit": 500,
                }
            ),
            parsed_json={
                "dataset": "dws_sales_orders",
                "metrics": ["gmv"],
                "dimensions": ["city"],
                "filters": [],
                "order_by": [{"field": "gmv", "direction": "desc"}],
                "limit": 500,
            },
            prompt_tokens=80,
            completion_tokens=40,
            latency_ms=10,
        )
    )
    test_app.dependency_overrides[get_connector_resolver] = lambda: lambda _ds: connector
    test_app.dependency_overrides[get_nl2sql_orchestrator] = lambda: NL2SQLOrchestrator(
        session=db_session,
        connector_resolver=lambda _ds: connector,
        llm_gateway=LLMGateway(
            settings=test_settings, session=db_session, provider=mock_provider, auto_commit=False
        ),
        llm_configured=True,
    )

    admin_token = await _login(client, "admin", "AdminPass!2026")
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Session persists & returns dataset_id
    s_resp = await client.post(
        "/api/v1/chat/sessions",
        headers=headers,
        json={"title": "250行测试", "domain": "sales", "dataset_id": ds_id},
    )
    assert s_resp.status_code == 201
    assert s_resp.json()["dataset_id"] == ds_id
    session_id = s_resp.json()["id"]

    ask_resp = await client.post(
        f"/api/v1/chat/sessions/{session_id}/ask",
        headers=headers,
        json={"domain": "sales", "question": "查询各城市GMV", "clarification_selected": True},
    )
    evts = _parse_sse(ask_resp.text)
    res_evt = next(e["data"] for e in evts if e["event"] == "result")
    assert res_evt["row_count"] == 250
    assert res_evt["truncated"] is False

    msgs = (
        await client.get(f"/api/v1/chat/sessions/{session_id}/messages", headers=headers)
    ).json()
    assistant_msg_id = next(m["id"] for m in msgs if m["role"] == "assistant")

    json_exp = await client.get(
        f"/api/v1/chat/messages/{assistant_msg_id}/export?format=json", headers=headers
    )
    assert json_exp.status_code == 200
    assert json_exp.json()["row_count"] == 250
    assert len(json_exp.json()["rows"]) == 250
    assert json_exp.json()["truncated"] is False

    csv_exp = await client.get(
        f"/api/v1/chat/messages/{assistant_msg_id}/export?format=csv", headers=headers
    )
    assert csv_exp.status_code == 200
    csv_lines = [line for line in csv_exp.text.lstrip("\ufeff").splitlines() if line.strip()]
    assert len(csv_lines) == 251  # 1 header + 250 data rows

    # Recompute step_order must be strictly [1, 2, 3, 4]
    recomp = await client.post(
        "/api/v1/chat/recompute",
        headers=headers,
        json={
            "dataset": "dws_sales_orders",
            "metrics": ["gmv"],
            "dimensions": ["city"],
            "filters": [],
            "limit": 500,
        },
    )
    assert recomp.status_code == 200
    rt_id = uuid.UUID(recomp.json()["query_trace_id"])
    r_steps = list(
        (
            await db_session.execute(
                select(QueryTraceStep)
                .where(QueryTraceStep.query_trace_id == rt_id)
                .order_by(QueryTraceStep.step_order.asc())
            )
        )
        .scalars()
        .all()
    )
    assert [s.step_order for s in r_steps] == [1, 2, 3, 4]


@pytest.mark.asyncio
async def test_recent_history_rewrite_and_competing_datasets_and_qa_low(
    sales_operator,
    test_app: FastAPI,
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    from datetime import timedelta

    from app.db.base import utc_now
    from app.db.models.chat import ChatMessage, ChatSession

    seeded = await _seed_sales_semantic(
        db_session,
        test_settings,
        sales_domain_id=seeded_users["viewer"]["domain_id"],  # type: ignore[arg-type]
    )
    domain = seeded["domain"]
    datasource = seeded["datasource"]

    # 1. Recent history (8 prior messages -> rewrite sees latest messages msg7/msg8!)
    sess = ChatSession(user_id=seeded_users["admin"]["id"], domain_id=domain.id, title="多轮")  # type: ignore[arg-type]
    db_session.add(sess)
    await db_session.flush()
    from app.modules.auth.dependencies import get_auth_service

    auth = get_auth_service(db_session, test_settings)
    principal = await auth.security_context(sess.user_id)
    base_time = utc_now() - timedelta(minutes=10)
    for i in range(1, 9):
        db_session.add(
            ChatMessage(
                session_id=sess.id,
                role="user" if i % 2 == 1 else "assistant",
                content=f"HIST_MSG_{i}",
                metadata_json={"access_stamp": principal.stamp},
                created_at=base_time + timedelta(seconds=i * 10),
            )
        )
    await db_session.commit()

    sqlite_conn = _build_sales_sqlite()
    seen_rewrite_prompt: dict[str, str] = {}

    def _hist_handler(req: LLMRequest) -> LLMResponse:
        txt = json.dumps(req.messages, ensure_ascii=False)
        if "指代改写" in txt:
            seen_rewrite_prompt["content"] = txt
            return LLMResponse(
                provider="mock",
                model="gpt-4o-mini",
                content='{"rewritten_question": "查询各城市GMV", "needs_rewrite": true}',
                parsed_json={"rewritten_question": "查询各城市GMV", "needs_rewrite": True},
                prompt_tokens=40,
                completion_tokens=20,
                latency_ms=5,
            )
        if "修复" in txt:
            fixed_sql = (
                "SELECT city, SUM(gmv_amount) AS gmv FROM dws_sales_orders GROUP BY city LIMIT 10"
            )
            payload = {"sql": fixed_sql, "explanation": "repaired"}
            return LLMResponse(
                provider="mock",
                model="gpt-4o-mini",
                content=json.dumps(payload),
                parsed_json=payload,
                prompt_tokens=50,
                completion_tokens=20,
                latency_ms=5,
            )
        return LLMResponse(
            provider="mock",
            model="gpt-4o-mini",
            content=json.dumps(
                {
                    "dataset": "dws_sales_orders",
                    "metrics": ["gmv"],
                    "dimensions": ["city"],
                    "filters": [],
                    "limit": 10,
                }
            ),
            parsed_json={
                "dataset": "dws_sales_orders",
                "metrics": ["gmv"],
                "dimensions": ["city"],
                "filters": [],
                "limit": 10,
            },
            prompt_tokens=50,
            completion_tokens=20,
            latency_ms=5,
        )

    provider = MockTestProvider(handler=_hist_handler)
    raw_stack = (
        'Traceback (most recent call last):\n  File "x.py", line 1, in f\nRuntimeError: boom'
    )
    repair_conn = _InMemorySQLiteConnector(sqlite_conn, fail_once_msg=raw_stack)
    test_app.dependency_overrides[get_connector_resolver] = lambda: lambda _ds: repair_conn
    test_app.dependency_overrides[get_nl2sql_orchestrator] = lambda: NL2SQLOrchestrator(
        session=db_session,
        connector_resolver=lambda _ds: repair_conn,
        llm_gateway=LLMGateway(
            settings=test_settings, session=db_session, provider=provider, auto_commit=False
        ),
        llm_configured=True,
    )

    admin_token = await _login(client, "admin", "AdminPass!2026")
    headers = {"Authorization": f"Bearer {admin_token}"}
    resp = await client.post(
        f"/api/v1/chat/sessions/{sess.id}/ask",
        headers=headers,
        json={"domain": "sales", "question": "那它按城市呢", "clarification_selected": True},
    )
    assert resp.status_code == 200
    evts = _parse_sse(resp.text)
    assert evts[-1]["data"]["status"] == "completed"
    assert "HIST_MSG_8" in seen_rewrite_prompt.get("content", "")
    assert "HIST_MSG_1" not in seen_rewrite_prompt.get("content", "")

    # Verify DB repair CHAIN step uses distinct name ("DB 错误自修复决策 #1")
    tid = uuid.UUID(evts[-1]["data"]["query_trace_id"])
    steps = list(
        (
            await db_session.execute(
                select(QueryTraceStep).where(QueryTraceStep.query_trace_id == tid)
            )
        )
        .scalars()
        .all()
    )
    chain_rep = [s for s in steps if s.span_kind == "CHAIN" and s.stage == "repair"]
    llm_rep = [s for s in steps if s.span_kind == "LLM" and s.stage == "repair"]
    assert chain_rep and llm_rep
    assert chain_rep[0].name != llm_rep[0].name
    assert "决策" in chain_rep[0].name

    # 2. Competing datasets with equal relevance score trigger clarification
    ds2 = Dataset(
        domain_id=domain.id,
        datasource_id=datasource.id,
        code="dws_sales_orders_v2",
        name="销售订单宽表",
        description="按日汇总的订单金额与城市维度",
        source_schema=None,
        source_table="dws_sales_orders",
        is_active=True,
    )
    db_session.add(ds2)
    await db_session.commit()

    clar_resp = await client.post(
        "/api/v1/chat/ask",
        headers=headers,
        json={"domain": "sales", "question": "销售订单宽表"},
    )
    clar_evts = _parse_sse(clar_resp.text)
    assert any(e["event"] == "clarification" for e in clar_evts)
    assert clar_evts[-1]["data"]["status"] == "clarification_required"
    clar_card = next(e["data"] for e in clar_evts if e["event"] == "clarification")
    assert len(clar_card["options"]) == 2

    # 3. DLP block sets trace.guard_status == "blocked" (not "pending")
    from app.modules.llm_gateway.contracts import EgressBlockedError

    class _AlwaysBlockGateway:
        async def structured_json(self, **_kwargs: Any) -> Any:
            raise EgressBlockedError("blocked by DLP", dlp_level="L1", matched_rules=["TEST_BLOCK"])

    test_app.dependency_overrides[get_nl2sql_orchestrator] = lambda: NL2SQLOrchestrator(
        session=db_session,
        connector_resolver=lambda _ds: repair_conn,
        llm_gateway=_AlwaysBlockGateway(),  # type: ignore[arg-type]
        llm_configured=True,
    )
    dlp_resp = await client.post(
        "/api/v1/chat/ask",
        headers=headers,
        json={
            "domain": "sales",
            "question": "查询各城市GMV",
            "dataset_ref": "dws_sales_orders",
            "clarification_selected": True,
        },
    )
    dlp_evts = _parse_sse(dlp_resp.text)
    assert dlp_evts[-1]["data"]["status"] == "failed"
    dlp_tid = uuid.UUID(dlp_evts[-1]["data"]["query_trace_id"])
    dlp_trace = await db_session.get(QueryTrace, dlp_tid)
    assert dlp_trace is not None
    assert dlp_trace.guard_status == "blocked"


def test_sqlite_quarter_grouping_executes_q1_to_q4() -> None:
    ds = Dataset(
        id=uuid.uuid4(),
        domain_id=uuid.uuid4(),
        datasource_id=uuid.uuid4(),
        code="orders",
        name="Orders",
        source_schema=None,
        source_table="orders",
        default_time_column="pay_date",
        columns_json=[{"name": "pay_date"}, {"name": "gmv_amount"}],
    )
    metrics = [
        Metric(
            dataset_id=ds.id,
            code="gmv",
            name="GMV",
            expression_sql="SUM(gmv_amount)",
            is_active=True,
        )
    ]
    dims = [
        Dimension(
            dataset_id=ds.id,
            code="pay_date",
            name="支付日期",
            column_expr="pay_date",
            is_time_dimension=True,
            is_active=True,
        )
    ]
    spec = SemanticQuerySpec.model_validate(
        {
            "dataset": "orders",
            "metrics": ["gmv"],
            "dimensions": ["pay_date"],
            "time_range": {
                "column": "pay_date",
                "start": "2026-01-01",
                "end": "2026-12-31",
                "granularity": "quarter",
            },
            "order_by": [{"field": "pay_date", "direction": "asc"}],
            "limit": 10,
        }
    )
    compiled = compile_semantic_spec(
        spec, dataset=ds, metrics=metrics, dimensions=dims, dialect="sqlite"
    )

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE orders (pay_date TEXT, gmv_amount REAL)")
    conn.executemany(
        "INSERT INTO orders VALUES (?, ?)",
        [
            ("2026-01-15", 100.0),
            ("2026-03-20", 50.0),
            ("2026-05-02", 200.0),
            ("2026-08-20", 300.0),
            ("2026-12-01", 400.0),
        ],
    )
    rows = conn.execute(compiled.sql).fetchall()
    assert rows == [
        ("2026-Q1", 150.0),
        ("2026-Q2", 200.0),
        ("2026-Q3", 300.0),
        ("2026-Q4", 400.0),
    ]


@pytest.mark.asyncio
async def test_local_fallback_time_boundaries_and_session_default_dataset(
    sales_operator,
    test_app: FastAPI,
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    seeded = await _seed_sales_semantic(
        db_session,
        test_settings,
        sales_domain_id=seeded_users["viewer"]["domain_id"],  # type: ignore[arg-type]
    )
    domain = seeded["domain"]
    datasource = seeded["datasource"]
    ds1 = seeded["dataset"]

    sqlite_conn = _build_sales_sqlite()
    connector = _InMemorySQLiteConnector(sqlite_conn)
    test_app.dependency_overrides[get_connector_resolver] = lambda: lambda _ds: connector
    test_app.dependency_overrides[get_llm_gateway] = lambda: None
    test_app.dependency_overrides[get_nl2sql_orchestrator] = lambda: NL2SQLOrchestrator(
        session=db_session,
        connector_resolver=lambda _ds: connector,
        llm_gateway=None,
        llm_configured=False,
    )

    admin_token = await _login(client, "admin", "AdminPass!2026")
    headers = {"Authorization": f"Bearer {admin_token}"}

    # 1. "近17天" must NOT match "7天"; "上周一" must NOT match "上周"
    for q in ("查询近17天GMV", "查询上周一GMV"):
        r = await client.post(
            "/api/v1/chat/ask",
            headers=headers,
            json={"domain": "sales", "question": q},
        )
        evts = _parse_sse(r.text)
        assert evts[-1]["data"]["status"] == "clarification_required", q
        assert any(e["event"] == "clarification" for e in evts), q
        assert len(connector.executed_sqls) == 0, q

    # 2. Competing dataset exists, yet session bound to ds1.id uses session default cleanly
    ds2 = Dataset(
        domain_id=domain.id,
        datasource_id=datasource.id,
        code="dws_sales_orders_dup",
        name="销售订单宽表",
        description="按日汇总的订单金额与城市维度",
        source_schema=None,
        source_table="dws_sales_orders",
        is_active=True,
    )
    db_session.add(ds2)
    await db_session.commit()

    sess_resp = await client.post(
        "/api/v1/chat/sessions",
        headers=headers,
        json={"title": "绑定数据集会话", "domain": "sales", "dataset_id": str(ds1.id)},
    )
    assert sess_resp.status_code == 201
    sid = sess_resp.json()["id"]

    ask_resp = await client.post(
        f"/api/v1/chat/sessions/{sid}/ask",
        headers=headers,
        json={"domain": "sales", "question": "查询各城市GMV"},
    )
    ask_evts = _parse_sse(ask_resp.text)
    assert ask_evts[-1]["data"]["status"] == "completed"
    tid = uuid.UUID(ask_evts[-1]["data"]["query_trace_id"])
    tr = await db_session.get(QueryTrace, tid)
    assert tr is not None
    assert tr.dataset_id == ds1.id


def _wave1_pipeline(
    session: AsyncSession,
    settings: Settings,
    connector: _InMemorySQLiteConnector,
    outputs: list[dict[str, Any]],
) -> tuple[NL2SQLOrchestrator, MockTestProvider]:
    def respond(request: LLMRequest) -> LLMResponse:
        reply = outputs.pop(0)
        return LLMResponse(
            provider="mock",
            model=request.model,
            content=json.dumps(reply),
            parsed_json=reply,
            latency_ms=1,
        )

    provider = MockTestProvider(handler=respond)
    gateway = LLMGateway(settings=settings, session=session, provider=provider, auto_commit=False)
    return NL2SQLOrchestrator(
        session=session,
        connector_resolver=lambda _: connector,
        llm_gateway=gateway,
        llm_configured=True,
    ), provider


def _wave1_user(users: dict[str, dict[str, object]], role: str) -> UserSecurityContext:
    return UserSecurityContext.model_validate(
        dict(
            user_id=users["admin"]["id"],
            username=role,
            email=f"{role}@test.com",
            roles=[role],
            capabilities=["trace:read", "trace:view_dev", "chat:unmodeled_query"]
            if role in ("admin", "analyst")
            else [],
            attributes_json={"region": ["east"]},
            allowed_domain_ids=[users["viewer"]["domain_id"]],
        )
    )


async def _wave1_ask(
    orch: NL2SQLOrchestrator, ctx: UserSecurityContext, **kwargs: Any
) -> list[dict[str, Any]]:
    return [event.model_dump() async for event in orch.stream_ask(user_ctx=ctx, **kwargs)]


@pytest.mark.parametrize("compile_failure", [True, False])
async def test_capability_route_budget_and_span(
    sales_operator,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
    compile_failure: bool,
) -> None:
    await _seed_sales_semantic(
        db_session, test_settings, sales_domain_id=seeded_users["viewer"]["domain_id"]
    )
    question = "查询 GMV 排名"
    refusal = (
        {"dataset": "dws_sales_orders", "metrics": ["unmodeled_metric"]}
        if compile_failure
        else {"needs_track2": True, "fallback_reason": "窗口函数"}
    )
    bad_sql = {"sql": "SELECT * FROM dws_sales_orders"}
    good_sql = {"sql": "SELECT city FROM dws_sales_orders"}
    connector = _InMemorySQLiteConnector(_build_sales_sqlite())
    orch, provider = _wave1_pipeline(
        db_session,
        test_settings,
        connector,
        [
            {"rewritten_question": question},
            refusal,
            bad_sql,
            bad_sql if compile_failure else good_sql,
            good_sql,
        ],
    )
    events = await _wave1_ask(
        orch,
        _wave1_user(seeded_users, "viewer"),
        question=question,
        history=[{"role": "user", "content": "按城市"}],
    )
    assert len(provider.recorded_requests) == MAX_LLM_CALLS_PER_ASK == 4
    assert all(req.max_retries == 0 for req in provider.recorded_requests)
    assert "Track 1" in str(provider.recorded_requests[1].messages)
    trace_id = uuid.UUID(events[-1]["query_trace_id"])
    trace = await db_session.get(QueryTrace, trace_id)
    assert trace and trace.llm_call_count == 4 and trace.track == "track2_sql"
    assert trace.caliber_badge == "metric_backed_exploratory"
    span = await db_session.scalar(
        select(QueryTraceStep).where(
            QueryTraceStep.query_trace_id == trace_id, QueryTraceStep.stage == "route_fallback"
        )
    )
    assert span and span.span_kind == "CHAIN"
    assert span.attributes_json == {
        "from_track": "track1_spec",
        "to_track": "track2_sql",
        "llm_calls_used": 2,
        "llm_budget_max": 4,
        "fallback_reason": "SPEC_UNKNOWN_METRIC" if compile_failure else "窗口函数",
    }
    assert any(e.get("step", {}).get("id") == str(span.id) for e in events)
    assert "fallback_reason" not in str(events) and "SELECT" not in str(events)
    if compile_failure:
        assert not connector.executed_sqls and events[-1]["status"] == "failed"
    else:
        assert events[-1]["status"] == "completed"
        assert "SELECT" in connector.executed_sqls[0]
        assert [e["caliber_badge"] for e in events if "caliber_badge" in e] == [
            trace.caliber_badge
        ] * 2


@pytest.mark.parametrize("deny", ["no_egress", "track1_spec", "disabled"])
async def test_fallback_respects_policy_and_hint(
    sales_operator,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
    deny: str,
) -> None:
    seed = await _seed_sales_semantic(
        db_session, test_settings, sales_domain_id=seeded_users["viewer"]["domain_id"]
    )
    seed["dataset"].no_egress = deny == "no_egress"
    seed["dataset"].allow_track2_sql = deny != "disabled"
    await db_session.commit()
    connector = _InMemorySQLiteConnector(_build_sales_sqlite())
    orch, provider = _wave1_pipeline(db_session, test_settings, connector, [{"needs_track2": True}])
    events = await _wave1_ask(
        orch,
        _wave1_user(seeded_users, "admin"),
        question="GMV 明细",
        track_hint="track1_spec" if deny == "track1_spec" else None,
        history=[{"role": "user", "content": "上次"}] if deny == "no_egress" else [],
    )
    assert len(provider.recorded_requests) == (0 if deny == "no_egress" else 1)
    assert not connector.executed_sqls
    assert events[-1]["status"] in ("failed", "clarification_required")


class _CatalogConnector(_InMemorySQLiteConnector):
    def __init__(self) -> None:
        super().__init__(_build_sales_sqlite())
        self.reads: list[tuple[bool, str | None]] = []

    async def list_tables(
        self,
        schema: str | None = None,
        *,
        include_columns: bool = True,
        table_name: str | None = None,
    ) -> list[TableMeta]:
        self.reads.append((include_columns, table_name))
        if not include_columns:
            return [
                TableMeta(table_name=name, comment="订单")
                for name in ["dws_sales_orders", *(f"other_{i}" for i in range(6))]
            ]
        assert table_name == "dws_sales_orders"
        return [
            TableMeta(
                table_name=table_name,
                columns=[ColumnMeta(name="city", data_type="TEXT", comment="下单城市")],
            )
        ]


@pytest.mark.parametrize("role", ["admin", "analyst"])
async def test_cold_start_two_stage_clarification_and_guard(
    sales_operator,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
    role: str,
) -> None:
    source = DataSource(
        name="raw",
        engine_type="sqlite",
        credentials_encrypted="unused",
        last_test_status="ok_readonly",
        max_rows=2,
    )
    db_session.add(source)
    await db_session.commit()
    connector = _CatalogConnector()
    orch, provider = _wave1_pipeline(
        db_session, test_settings, connector, [{"sql": "SELECT city FROM dws_sales_orders"}]
    )
    ctx = _wave1_user(seeded_users, role)
    events = await _wave1_ask(
        orch, ctx, question="订单", datasource_id=source.id if role == "admin" else None
    )
    assert events[-1]["status"] == "clarification_required"
    options = events[-2]["options"]
    assert len(options) == 5 and not provider.recorded_requests
    assert connector.reads == [(False, None)]
    choice = options[0]
    assert choice["datasource_id"] == str(source.id) and choice["anchored_table"] == str(
        uuid.uuid5(source.id, "dws_sales_orders")
    )
    result = await _wave1_ask(
        orch,
        ctx,
        question="订单",
        datasource_id=source.id,
        anchored_table=choice["anchored_table"],
        clarification_selected=True,
    )
    assert result[-1]["status"] == "completed", result
    assert connector.reads == [(False, None), (False, None), (True, "dws_sales_orders")]
    assert len(provider.recorded_requests) == 1
    prompt = str(provider.recorded_requests[0].messages)
    assert "下单城市" in prompt and "other_" not in prompt and "上海" not in prompt
    assert "LIMIT 2" in connector.executed_sqls[0]
    assert [e["caliber_badge"] for e in result if "caliber_badge" in e] == ["unmodeled_sql"] * 2
    trace = await db_session.get(QueryTrace, uuid.UUID(result[-1]["query_trace_id"]))
    assert trace and not trace.dataset_id and trace.datasource_id == source.id
    assert trace.caliber_badge == "unmodeled_sql" and trace.guard_status == "pass"
    span = await db_session.scalar(
        select(QueryTraceStep).where(
            QueryTraceStep.query_trace_id == trace.id, QueryTraceStep.stage == "route_fallback"
        )
    )
    assert span and span.attributes_json["llm_calls_used"] == 0


@pytest.mark.parametrize(
    ("role", "enabled", "no_egress", "expected"),
    [
        ("viewer", True, False, "UNMODELED_QUERY_FORBIDDEN"),
        ("analyst", False, False, "UNMODELED_QUERY_DISABLED"),
        ("admin", True, True, "UNMODELED_EGRESS_BLOCKED"),
    ],
)
async def test_cold_start_block_before_schema(
    sales_operator,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
    role: str,
    enabled: bool,
    no_egress: bool,
    expected: str,
) -> None:
    source = DataSource(
        name="raw",
        engine_type="sqlite",
        credentials_encrypted="unused",
        allow_unmodeled_query=enabled,
        last_test_status="ok_readonly",
        connection_meta_json={"no_egress": no_egress},
    )
    db_session.add(source)
    await db_session.commit()
    connector = _CatalogConnector()
    orch, provider = _wave1_pipeline(db_session, test_settings, connector, [])
    events = await _wave1_ask(
        orch,
        _wave1_user(seeded_users, role),
        question="看明细",
        datasource_id=source.id,
        history=[{"role": "user", "content": "context"}],
    )
    assert events[-2]["code"] == expected
    trace = await db_session.get(QueryTrace, uuid.UUID(events[-1]["query_trace_id"]))
    assert trace and trace.guard_status == "blocked"
    assert not connector.reads and not connector.executed_sqls and not provider.recorded_requests


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM dws_sales_orders",
        "DELETE FROM dws_sales_orders",
        "SELECT city FROM other_1",
        "SELECT city FROM dws_sales_orders; SELECT 1",
        "SELECT pg_sleep(3) FROM dws_sales_orders",
        "SELECT a.city FROM dws_sales_orders a JOIN dws_sales_orders b ON a.city=b.city",
    ],
)
async def test_cold_start_always_guarded(
    sales_operator,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
    sql: str,
) -> None:
    source = DataSource(
        name="raw",
        engine_type="sqlite",
        credentials_encrypted="unused",
        last_test_status="ok_readonly",
    )
    db_session.add(source)
    await db_session.commit()
    connector = _CatalogConnector()
    orch, provider = _wave1_pipeline(db_session, test_settings, connector, [{"sql": sql}] * 3)
    events = await _wave1_ask(
        orch,
        _wave1_user(seeded_users, "admin"),
        question="按城市统计",
        datasource_id=source.id,
        anchored_table="dws_sales_orders",
    )
    trace = await db_session.get(QueryTrace, uuid.UUID(events[-1]["query_trace_id"]))
    assert trace and trace.guard_status == "blocked"
    assert not connector.executed_sqls and 1 <= len(provider.recorded_requests) <= 3


def test_both_prompts_only_include_clean_small_authorized_enums() -> None:
    def dim(code: str, values: list[str], **kw: Any) -> Dimension:
        return Dimension(
            code=code,
            column_expr=code,
            name=code,
            enum_values_json=values,
            is_active=kw.pop("is_active", True),
            **kw,
        )

    dimensions = [
        dim("region", ["  华东  "] + [str(i) for i in range(49)]),
        dim("large", ["LARGE_PRIVATE"] * 51),
        dim("sensitive", ["PII_PRIVATE"], is_sensitive=True),
        dim("egress", ["BLOCK_PRIVATE"], no_egress=True),
        dim("cls", ["CLS_PRIVATE"]),
        dim("inactive", ["INACTIVE_PRIVATE"], is_active=False),
        dim("dirty", ["", "a\nb", "ok", "ok"]),
    ]
    args: dict[str, Any] = dict(
        question="test",
        dataset=Dataset(code="orders", source_table="orders"),
        dimensions=dimensions,
        metrics=[],
        rules=[],
        golden_sqls=[],
        restricted_columns={"cls"},
    )
    for msgs in [
        build_track1_spec_messages(**args),
        build_track2_sql_messages(dialect="sqlite", **args),
    ]:
        assert "PRIVATE" not in str(msgs)
        data = json.loads(msgs[1]["content"])["dimensions"]
        assert len(data[0]["enum_values"]) == 50 and data[0]["enum_values"][0] == "华东"
        assert data[-1]["enum_values"] == ["ok"]
    assert "禁止传 0" in build_track1_spec_messages(**args)[0]["content"]


@pytest.mark.parametrize("sensitive", [False, True])
async def test_local_link_before_compile_and_private_trace(
    sales_operator,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
    sensitive: bool,
) -> None:
    await _seed_sales_semantic(
        db_session, test_settings, sales_domain_id=seeded_users["viewer"]["domain_id"]
    )
    dim = await db_session.scalar(select(Dimension).where(Dimension.code == "region"))
    assert dim
    dim.enum_values_json = ["east", "south"]
    dim.synonyms_json = ["华东区=east"]
    dim.is_sensitive = sensitive
    await db_session.commit()
    connector = _InMemorySQLiteConnector(_build_sales_sqlite())
    orch, provider = _wave1_pipeline(
        db_session,
        test_settings,
        connector,
        [
            {
                "dataset": "dws_sales_orders",
                "metrics": ["gmv"],
                "filters": [
                    {
                        "field": "region",
                        "op": "eq",
                        "value": "__LOCAL_0__" if sensitive else "华东区",
                    }
                ],
            }
        ],
    )
    events = await _wave1_ask(orch, _wave1_user(seeded_users, "admin"), question="华东区 GMV")
    assert events[-1]["status"] == "completed", events
    assert "east" in connector.executed_sqls[0]
    trace = await db_session.get(QueryTrace, uuid.UUID(events[-1]["query_trace_id"]))
    assert trace and trace.caliber_badge == "certified"
    steps = list(
        await db_session.scalars(
            select(QueryTraceStep).where(QueryTraceStep.query_trace_id == trace.id)
        )
    )
    span = next(s for s in steps if s.stage == "value_linking")
    assert span.attributes_json == {"filters": 1, "aligned": 1}
    if sensitive:
        assert "east" not in str(provider.recorded_requests) and "华东区" not in str(
            provider.recorded_requests
        )
        assert not trace.spec_json and "east" not in str(trace.guarded_sql)
        assert all("east" not in str(s.after_sql) for s in steps)


async def test_high_cardinality_local_trigrams_and_list_values(db_session: AsyncSession) -> None:
    dim = Dimension(
        code="region",
        column_expr="region",
        is_active=True,
        enum_values_json=["华东", "east_china", *(f"code_{i}" for i in range(50))],
    )
    spec = SemanticQuerySpec.model_validate(
        {
            "dataset": "sales",
            "metrics": ["gmv"],
            "filters": [
                {"field": "region", "op": "in", "value": ["华东区", "east_chin", "unmatched"]}
            ],
        }
    )
    linked, changed, private = await link_filter_values(db_session, spec, [dim], {})
    assert private and changed == 2
    assert linked.filters[0].value == ["华东", "east_china", "unmatched"]
    assert spec.filters[0].value[0] == "华东区"


async def test_source_scope_cannot_reclassify_inactive_registration(
    sales_operator,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    seed = await _seed_sales_semantic(
        db_session, test_settings, sales_domain_id=seeded_users["viewer"]["domain_id"]
    )
    seed["dataset"].is_active = False
    await db_session.commit()
    connector = _CatalogConnector()
    orch, provider = _wave1_pipeline(db_session, test_settings, connector, [])
    events = await _wave1_ask(
        orch,
        _wave1_user(seeded_users, "admin"),
        question="订单",
        datasource_id=seed["datasource"].id,
        anchored_table="dws_sales_orders",
    )
    assert events[-2]["code"] == "UNMODELED_TABLE_NOT_FOUND"
    assert connector.reads == [(False, None)] and not provider.recorded_requests


async def test_explicit_raw_source_scopes_semantic_retrieval_over_sse(
    sales_operator,
    test_app: FastAPI,
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    await _seed_sales_semantic(
        db_session, test_settings, sales_domain_id=seeded_users["viewer"]["domain_id"]
    )
    source = DataSource(
        name="raw",
        engine_type="sqlite",
        credentials_encrypted="unused",
        last_test_status="ok_readonly",
    )
    db_session.add(source)
    await db_session.commit()
    connector = _CatalogConnector()
    orch, provider = _wave1_pipeline(
        db_session, test_settings, connector, [{"sql": "SELECT city FROM dws_sales_orders"}]
    )
    test_app.dependency_overrides[get_nl2sql_orchestrator] = lambda: orch
    token = await _login(client, "viewer", "ViewerPass!2026")
    resp = await client.post(
        "/api/v1/chat/ask",
        headers={"Authorization": f"Bearer {token}"},
        json={"datasource_id": str(source.id), "question": "dws_sales_orders 各城市 GMV"},
    )
    events = _parse_sse(resp.text)
    assert not any(e["event"] == "result" for e in events)
    assert events[-1]["data"]["status"] != "completed"
    assert not provider.recorded_requests


async def test_same_name_metric_uuid_binds_compiler(
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, Any],
    client: AsyncClient,
    test_app: FastAPI,
) -> None:
    data = await _seed_sales_semantic(
        db_session, test_settings, sales_domain_id=seeded_users["viewer"]["domain_id"]
    )
    ds = data["dataset"]
    metrics = [
        Metric(dataset_id=ds.id, name="订单统计", code=code, status="certified", expression_sql=sql)
        for code, sql in [("row_total", "COUNT(*)"), ("region_total", "COUNT(DISTINCT region)")]
    ]
    metrics[0].description = "全部有效订单"
    metrics[1].description = "按region去重"
    db_session.add_all(metrics)
    await db_session.commit()
    conn = _InMemorySQLiteConnector(_build_sales_sqlite())
    # The planner deliberately emits the first metric even when the second was chosen.
    orch, provider = _wave1_pipeline(
        db_session,
        test_settings,
        conn,
        [{"dataset": ds.code, "metrics": ["row_total"]} for _ in range(2)],
    )
    test_app.dependency_overrides[get_nl2sql_orchestrator] = lambda: orch
    token = await _login(client, "admin", "AdminPass!2026")

    async def send(**extra: Any) -> list[dict[str, Any]]:
        resp = await client.post(
            "/api/v1/chat/ask",
            headers={"Authorization": f"Bearer {token}"},
            json={"question": "订单统计", "domain": "sales", **extra},
        )
        assert resp.status_code == 200
        return _parse_sse(resp.text)

    events = await send()
    opts = next(e["data"]["options"] for e in events if e["event"] == "clarification")
    assert {o["value"] for o in opts} == {str(m.id) for m in metrics}
    assert all(o["value"] == o["metric_id"] for o in opts)
    labels = " ".join(o["label"] for o in opts)
    assert "记录总数" in labels and "去重计数" in labels and "city" not in labels
    assert "全部有效订单" in labels and "region" not in labels
    repeated = await send(clarification_selected=True)
    assert any(e["event"] == "clarification" for e in repeated)
    assert not provider.recorded_requests
    for metric, expected in zip(metrics, [4, 2], strict=True):
        events = await send(selected_metric_id=str(metric.id), clarification_selected=True)
        result = next(e["data"] for e in events if e["event"] == "result")
        assert result["rows"] == [[expected]]
        assert ("DISTINCT" in conn.executed_sqls[-1].upper()) == (expected == 2)
    # Revoke only the chosen dependency after the card was issued.
    await grant_dataset_policy(
        db_session,
        tenant_id=ds.tenant_id,
        role_name="admin",
        dataset=ds,
        mode="all_rows",
        column_overrides={"region": "deny", "customer_phone": "mask_partial"},
    )
    await db_session.commit()
    revoked = await send(selected_metric_id=str(metrics[1].id), clarification_selected=True)
    assert revoked[-1]["data"]["status"] == "failed"
    metrics[1].expression_sql = "COUNT(customer_phone)"
    await db_session.commit()
    for bad_id in [metrics[1].id, uuid.uuid4()]:
        events = await send(selected_metric_id=str(bad_id), clarification_selected=True)
        assert events[-1]["data"]["status"] == "failed"
    assert len(conn.executed_sqls) == len(provider.recorded_requests) == 2


async def test_multi_turn_metric_then_entity_clarification_keeps_formula(
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, Any],
    client: AsyncClient,
    test_app: FastAPI,
) -> None:
    from app.db.models.semantic import DimensionValueEntry

    data = await _seed_sales_semantic(
        db_session, test_settings, sales_domain_id=seeded_users["viewer"]["domain_id"]
    )
    ds = data["dataset"]
    # Open_entity dimension with two ambiguous entries so align_planned triggers.
    prod_dim = Dimension(
        dataset_id=ds.id,
        code="city_entity",
        name="城市",
        column_expr="region",
        value_mode="open_entity",
        multi_match_policy="exact",
        ambiguity_policy="force_clarify",
    )
    # Use two same-aggregate metrics with NO description so safe business differentiation runs.
    metrics = [
        Metric(
            dataset_id=ds.id,
            name="区域订单量",
            code="cnt_all",
            status="certified",
            description="",
            expression_sql="COUNT(region)",
            unit="单",
        ),
        Metric(
            dataset_id=ds.id,
            name="区域订单量",
            code="cnt_cond",
            status="certified",
            description="",
            expression_sql="COUNT(CASE WHEN region = 'East' THEN 1 END)",
            unit="笔",
        ),
    ]
    db_session.add(prod_dim)
    db_session.add_all(metrics)
    await db_session.flush()
    db_session.add_all(
        [
            DimensionValueEntry(
                dimension_id=prod_dim.id,
                canonical_value="East",
                normalized_value="east",
                aliases_json=["华东"],
            ),
            DimensionValueEntry(
                dimension_id=prod_dim.id,
                canonical_value="North",
                normalized_value="north",
                aliases_json=["华东"],
            ),
        ]
    )
    await db_session.commit()
    conn = _InMemorySQLiteConnector(_build_sales_sqlite())
    # Planner always emits the first metric code; backend MUST lock to the selected metric UUID.
    planned_spec = {
        "dataset": ds.code,
        "metrics": ["cnt_all"],
        "filters": [{"field": "city_entity", "op": "eq", "value": "华东"}],
    }
    orch, provider = _wave1_pipeline(db_session, test_settings, conn, [planned_spec, planned_spec])
    test_app.dependency_overrides[get_nl2sql_orchestrator] = lambda: orch
    token = await _login(client, "admin", "AdminPass!2026")

    async def send(**extra: Any) -> list[dict[str, Any]]:
        resp = await client.post(
            "/api/v1/chat/ask",
            headers={"Authorization": f"Bearer {token}"},
            json={"question": "华东区域订单量", "domain": "sales", **extra},
        )
        assert resp.status_code == 200
        return _parse_sse(resp.text)

    # Turn 1: metric conflict card with safe business clues (same aggregate, no description).
    t1 = await send()
    m_card = next(e["data"] for e in t1 if e["event"] == "clarification")
    labels = " ".join(o["label"] for o in m_card["options"])
    assert "含条件筛选" in labels and "无条件筛选" in labels
    assert "cnt_all" not in labels and "cnt_cond" not in labels and "dws_sales_orders" not in labels

    # Turn 2: select second metric UUID -> hits entity clarification (binding option).
    chosen_id = str(metrics[1].id)
    t2 = await send(selected_metric_id=chosen_id, clarification_selected=True)
    e_card = next(e["data"] for e in t2 if e["event"] == "clarification")
    binding_opt = next(o for o in e_card["options"] if o.get("binding"))
    assert binding_opt["binding"]["canonical_value"] in {"East", "North"}

    # Turn 3: resend selected_metric_id + entity binding -> executes locked formula.
    t3 = await send(
        selected_metric_id=chosen_id,
        clarification_selected=True,
        bindings=[binding_opt["binding"]],
    )
    assert not any(e["event"] == "clarification" for e in t3)
    assert t3[-1]["data"]["status"] == "completed"
    assert "CASE" in conn.executed_sqls[-1].upper()
    assert len(provider.recorded_requests) == 1
    sent_payload = json.loads(provider.recorded_requests[0].messages[1]["content"])
    assert [m["code"] for m in sent_payload["metrics"]] == ["cnt_cond"]

    # Turn 4: new question without selected_metric_id triggers metric conflict again.
    t4 = await send()
    assert any(e["event"] == "clarification" for e in t4)
    t4_opts = next(e["data"]["options"] for e in t4 if e["event"] == "clarification")
    assert {o["metric_id"] for o in t4_opts} == {str(m.id) for m in metrics}
