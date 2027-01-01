"""Phase 2 regression tests (zero real external network calls, zero demo DB backfill)."""

from __future__ import annotations

import json
import math
import sqlite3
import uuid
from datetime import datetime
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from app.core.config import Settings, get_settings
from app.core.crypto import generate_master_key_b64
from app.core.logging import redact_text
from app.db.models.audit import QueryTrace, QueryTraceStep
from app.db.models.datasources import DataSource
from app.db.models.semantic import (
    BusinessRule,
    Dataset,
    Dimension,
    Domain,
    GoldenSQL,
    Metric,
    SemanticEmbedding,
    SemanticEmbeddingProfile,
)
from app.modules.audit.projection import project_trace_detail
from app.modules.datasources.connectors.base import (
    AsyncJobHandle,
    AsyncJobStatus,
    ConnectionTestResult,
    ExplainEstimate,
    QueryResult,
    TableMeta,
)
from app.modules.llm_gateway.gateway import LLMGateway
from app.modules.llm_gateway.providers import LLMRequest, LLMResponse, MockTestProvider
from app.modules.nl2sql.context_builder import build_planner_context
from app.modules.nl2sql.orchestrator import NL2SQLOrchestrator
from app.modules.nl2sql.table_selector import (
    TableSelectionLLMOutput,
    load_authorized_datasources,
    select_candidate_table,
)
from app.modules.query_guard import UserSecurityContext
from app.modules.semantic.embeddings.config import (
    SILICONFLOW_DEFAULT_EMBEDDINGS_URL,
    normalize_embedding_endpoint,
    resolve_embedding_profile,
)
from app.modules.semantic.embeddings.indexer import (
    SemanticEmbeddingIndexer,
    get_embedding_index_status,
    invalidate_entity_embeddings,
)
from app.modules.semantic.embeddings.provider import (
    EmbeddingProviderError,
    resolve_embedding_provider,
    validate_embedding_vectors,
)
from app.modules.semantic.embeddings.texts import (
    build_dimension_document,
    build_golden_document,
    build_metric_document,
)
from app.modules.semantic.repository import SemanticRepository
from app.modules.semantic.retrieval import hybrid_search
from app.modules.semantic.schemas import (
    DatasetUpdate,
    MetricUpdate,
    SemanticSearchRequest,
)
from app.modules.semantic.service import SemanticService
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession


def _unit_vec(dim: int, primary_idx: int, secondary_idx: int | None = None) -> list[float]:
    v = [0.01] * dim
    v[primary_idx % dim] = 1.0
    if secondary_idx is not None:
        v[secondary_idx % dim] = 0.8
    norm = math.sqrt(sum(x * x for x in v))
    return [round(x / norm, 6) for x in v]


def _make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "app_env": "test",
        "database_url": "sqlite+aiosqlite:///:memory:",
        "jwt_secret_key": "test-only-jwt-secret-key-with-sufficient-entropy-123456",
        "credentials_master_key": generate_master_key_b64(),
        "llm_api_key": "sk-chat-model-must-never-be-reused-0001",
    }
    base.update(overrides)
    return Settings(**base)


class _DummyConnector:
    def __init__(self) -> None:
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
        return QueryResult(
            columns=["metric_val"],
            column_types=["numeric"],
            rows=[[123.4]],
            row_count=1,
            truncated=False,
            duration_ms=2,
        )

    async def submit_async(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_seconds: int = 300,
        max_rows: int = 10000,
    ) -> AsyncJobHandle:
        return AsyncJobHandle(job_id="j1", datasource_id="d1", submitted_at=datetime.now())

    async def poll_async(self, handle: AsyncJobHandle) -> AsyncJobStatus:
        return AsyncJobStatus(job_id=handle.job_id, state="succeeded", updated_at=datetime.now())

    async def fetch_async_result(
        self, handle: AsyncJobHandle, *, max_rows: int = 10000
    ) -> QueryResult:
        return QueryResult(columns=[], rows=[], row_count=0, truncated=False, duration_ms=0)

    async def cancel_async(self, handle: AsyncJobHandle) -> bool:
        return True


def _make_mock_embedding_transport(
    dim: int,
    *,
    keyword_basis: dict[str, list[float]],
    default_vec: list[float] | None = None,
    recorded_calls: list[dict[str, Any]] | None = None,
    return_dim: int | None = None,
    raise_timeout: bool = False,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if raise_timeout:
            raise httpx.ReadTimeout("simulated timeout", request=request)
        body = json.loads(request.content.decode("utf-8"))
        if recorded_calls is not None:
            recorded_calls.append(
                {
                    "url": str(request.url),
                    "auth_present": "authorization" in {k.lower() for k in request.headers},
                    "body": body,
                }
            )
        inputs: list[str] = body["input"]
        out_dim = return_dim if return_dim is not None else dim
        data_items = []
        for idx, text in enumerate(inputs):
            chosen = default_vec if default_vec is not None else _unit_vec(out_dim, idx % out_dim)
            for needle, vec in keyword_basis.items():
                if needle in text:
                    chosen = vec
                    break
            data_items.append({"index": idx, "embedding": chosen[:out_dim]})
        return httpx.Response(200, json={"data": data_items})

    return httpx.MockTransport(handler)


# ---------------------------------------------------------------------------
# 1. Config, SiliconFlow credential isolation, egress & strict validation
# ---------------------------------------------------------------------------
def test_embedding_config_siliconflow_and_egress_isolation() -> None:
    # Default disabled
    p0, err0, _, key0 = resolve_embedding_profile(_make_settings())
    assert p0 is None
    assert err0 == "EMBEDDING_DISABLED"
    assert key0 == ""

    # URL normalization without duplicating /embeddings
    assert normalize_embedding_endpoint("siliconflow", "") == SILICONFLOW_DEFAULT_EMBEDDINGS_URL
    assert (
        normalize_embedding_endpoint("siliconflow", "https://api.siliconflow.cn/v1")
        == SILICONFLOW_DEFAULT_EMBEDDINGS_URL
    )
    assert (
        normalize_embedding_endpoint("siliconflow", "https://api.siliconflow.cn/v1/embeddings")
        == SILICONFLOW_DEFAULT_EMBEDDINGS_URL
    )

    # External blocked by default even when SILICONFLOW_API_KEY is present
    s_blocked = _make_settings(
        embedding_provider="siliconflow",
        embedding_model="Qwen/Qwen3-Embedding-4B",
        embedding_dim=1024,
        siliconflow_api_key="sf-fake-key-for-unit-test-only",
        embedding_allow_external=False,
    )
    prof_b, err_b, _, key_b = resolve_embedding_profile(s_blocked)
    assert prof_b is not None and prof_b.is_external_endpoint is True
    assert err_b == "EMBEDDING_EXTERNAL_DISABLED"
    assert key_b == ""

    # Must NEVER reuse LLM_API_KEY or EMBEDDING_API_KEY for SiliconFlow
    s_no_sf_key = _make_settings(
        embedding_provider="siliconflow",
        embedding_model="Qwen/Qwen3-Embedding-4B",
        embedding_dim=1024,
        embedding_allow_external=True,
        embedding_api_key="embed-key-should-not-be-used",
        siliconflow_api_key="",
    )
    prof_k, err_k, reason_k, _ = resolve_embedding_profile(s_no_sf_key)
    assert prof_k is not None
    assert err_k == "EMBEDDING_API_KEY_MISSING"
    assert reason_k and "SILICONFLOW_API_KEY" in reason_k

    # Valid SiliconFlow config reads ONLY SILICONFLOW_API_KEY and hides it in safe dict
    sf_secret = "sf-unit-test-secret-token-9999"
    s_ok = _make_settings(
        embedding_provider="siliconflow",
        embedding_api_base_url="https://api.siliconflow.cn/v1/embeddings",
        embedding_model="Qwen/Qwen3-Embedding-4B",
        embedding_model_version="v1",
        embedding_dim=1024,
        embedding_allow_external=True,
        siliconflow_api_key=sf_secret,
    )
    prof_ok, err_ok, _, key_ok = resolve_embedding_profile(s_ok)
    assert err_ok is None and prof_ok is not None
    assert key_ok == sf_secret
    assert sf_secret not in json.dumps(prof_ok.to_safe_dict())
    assert "SILICONFLOW_API_KEY=[REDACTED]" in redact_text(f"SILICONFLOW_API_KEY={sf_secret}")

    # SSRF metadata host always blocked even with allow_external=True
    s_ssrf = _make_settings(
        embedding_provider="openai_compatible",
        embedding_api_base_url="http://169.254.169.254/latest/meta-data",
        embedding_model="bge-m3",
        embedding_allow_external=True,
        embedding_api_key="dummy-key",
    )
    _, err_ssrf, _, _ = resolve_embedding_profile(s_ssrf)
    assert err_ssrf == "EMBEDDING_SSRF_BLOCKED"


def test_embedding_vector_validation_never_truncates_or_pads() -> None:
    # Mismatch 1536 vs expected 1024 -> rejected!
    with pytest.raises(EmbeddingProviderError) as exc_info:
        validate_embedding_vectors([_unit_vec(1536, 0)], expected_count=1, expected_dim=1024)
    assert exc_info.value.code == "EMBEDDING_DIMENSION_MISMATCH"

    # Mismatch 768 vs expected 1024 -> rejected!
    with pytest.raises(EmbeddingProviderError) as exc_info2:
        validate_embedding_vectors([_unit_vec(768, 0)], expected_count=1, expected_dim=1024)
    assert exc_info2.value.code == "EMBEDDING_DIMENSION_MISMATCH"

    # Non-finite / boolean / zero vector / count mismatch rejected
    with pytest.raises(EmbeddingProviderError) as exc_nan:
        validate_embedding_vectors([[float("nan"), 1.0]], expected_count=1, expected_dim=2)
    assert exc_nan.value.code == "EMBEDDING_NON_FINITE_VECTOR"

    with pytest.raises(EmbeddingProviderError) as exc_zero:
        validate_embedding_vectors([[0.0, 0.0]], expected_count=1, expected_dim=2)
    assert exc_zero.value.code == "EMBEDDING_ZERO_VECTOR"

    with pytest.raises(EmbeddingProviderError) as exc_cnt:
        validate_embedding_vectors([[1.0, 0.0]], expected_count=2, expected_dim=2)
    assert exc_cnt.value.code == "EMBEDDING_COUNT_MISMATCH"


async def test_siliconflow_provider_mock_transport_and_dimension_guard() -> None:
    recorded: list[dict[str, Any]] = []
    s = _make_settings(
        embedding_provider="siliconflow",
        embedding_api_base_url="https://api.siliconflow.cn/v1/embeddings",
        embedding_model="Qwen/Qwen3-Embedding-4B",
        embedding_dim=1024,
        embedding_allow_external=True,
        siliconflow_api_key="sf-mock-token-not-real",
    )
    vec_1024 = _unit_vec(1024, 3)
    transport = _make_mock_embedding_transport(
        1024, keyword_basis={"营收": vec_1024}, recorded_calls=recorded
    )
    prof, provider, err_code, _ = resolve_embedding_provider(s, transport=transport)
    assert err_code is None and prof is not None and provider is not None

    vecs = await provider.embed_texts(["净营收指标"], content_kind="schema", no_egress=False)
    assert len(vecs) == 1 and len(vecs[0]) == 1024
    assert recorded[0]["url"] == "https://api.siliconflow.cn/v1/embeddings"
    assert recorded[0]["body"]["model"] == "Qwen/Qwen3-Embedding-4B"
    assert recorded[0]["body"]["dimensions"] == 1024

    # no_egress blocks external call BEFORE HTTP request
    with pytest.raises(EmbeddingProviderError) as exc_eg:
        await provider.embed_texts(["敏感财务指标"], content_kind="query", no_egress=True)
    assert exc_eg.value.code == "NO_EGRESS_POLICY"
    assert len(recorded) == 1  # zero extra HTTP calls

    # Raw detail row dump in query blocked by DLP before HTTP request
    with pytest.raises(EmbeddingProviderError) as exc_dlp:
        await provider.embed_texts(
            ['{"order_id": "O1001", "customer_phone": "13800138000", "amount": 99}'],
            content_kind="query",
            no_egress=False,
        )
    assert exc_dlp.value.code == "EMBEDDING_DLP_BLOCKED"
    assert len(recorded) == 1

    # Simulated server returning wrong dimension (512 instead of 1024) -> rejected!
    bad_transport = _make_mock_embedding_transport(
        1024, keyword_basis={"营收": _unit_vec(512, 3)}, return_dim=512
    )
    _, bad_provider, _, _ = resolve_embedding_provider(s, transport=bad_transport)
    assert bad_provider is not None
    with pytest.raises(EmbeddingProviderError) as exc_dim:
        await bad_provider.embed_texts(["净营收"])
    assert exc_dim.value.code == "EMBEDDING_DIMENSION_MISMATCH"

    # Simulated timeout -> safe EMBEDDING_TIMEOUT code, zero key leak
    timeout_transport = _make_mock_embedding_transport(1024, keyword_basis={}, raise_timeout=True)
    _, timeout_provider, _, _ = resolve_embedding_provider(
        _make_settings(
            embedding_provider="siliconflow",
            embedding_model="Qwen/Qwen3-Embedding-4B",
            embedding_dim=1024,
            embedding_allow_external=True,
            siliconflow_api_key="sf-super-secret-xyz",
            embedding_max_retries=0,
        ),
        transport=timeout_transport,
    )
    assert timeout_provider is not None
    with pytest.raises(EmbeddingProviderError) as exc_to:
        await timeout_provider.embed_texts(["净营收"])
    assert exc_to.value.code == "EMBEDDING_TIMEOUT"
    assert "sf-super-secret-xyz" not in exc_to.value.detail


# ---------------------------------------------------------------------------
# 2. Reversible Alembic Migration 0008_semantic_embeddings
# ---------------------------------------------------------------------------
def test_migration_0008_upgrade_and_downgrade_roundtrip(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "mig_test.sqlite3"
    async_url = f"sqlite+aiosqlite:///{db_file}"
    sync_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", async_url)
    get_settings.cache_clear()
    try:
        cfg = Config("alembic.ini")
        command.upgrade(cfg, "head")

        engine = create_engine(sync_url)
        try:
            tables = set(inspect(engine).get_table_names())
            assert "semantic_embeddings" in tables
            assert "semantic_embedding_profiles" in tables
            # Existing tables untouched with embedding column present
            assert "embedding" in {c["name"] for c in inspect(engine).get_columns("datasets")}
            assert "embedding" in {c["name"] for c in inspect(engine).get_columns("metrics")}
            assert "embedding" in {c["name"] for c in inspect(engine).get_columns("golden_sqls")}
        finally:
            engine.dispose()

        command.downgrade(cfg, "0007_dimension_modes")
        engine2 = create_engine(sync_url)
        try:
            tables_after = set(inspect(engine2).get_table_names())
            assert "semantic_embeddings" not in tables_after
            assert "semantic_embedding_profiles" not in tables_after
            assert "embedding" in {c["name"] for c in inspect(engine2).get_columns("datasets")}
        finally:
            engine2.dispose()
    finally:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 3. Fixture helpers for semantic indexing, RRF hybrid search & table selection
# ---------------------------------------------------------------------------
async def _seed_two_sales_datasets(db_session: AsyncSession) -> dict[str, Any]:
    ds_src = DataSource(
        name="dw_ro",
        engine_type="sqlite",
        connection_meta_json={"database": "dw"},
        credentials_encrypted="v1:dummy",
        encryption_key_version="v1",
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    dom_sales = (
        await db_session.execute(select(Domain).where(Domain.code == "sales"))
    ).scalar_one_or_none()
    if dom_sales is None:
        dom_sales = Domain(code="sales", name="销售域", egress_dlp_level="L1", no_egress=False)
        db_session.add(dom_sales)
    dom_fin = (
        await db_session.execute(select(Domain).where(Domain.code == "finance"))
    ).scalar_one_or_none()
    if dom_fin is None:
        dom_fin = Domain(code="finance", name="高敏财务域", egress_dlp_level="L1", no_egress=True)
        db_session.add(dom_fin)
    db_session.add(ds_src)
    await db_session.flush()

    ds_orders = Dataset(
        domain_id=dom_sales.id,
        datasource_id=ds_src.id,
        code="sales_orders",
        name="销售订单汇总表",
        description="按日汇总各城市各品类订单与收入数据",
        source_table="sales_orders",
        default_time_column="pay_date",
        allow_track2_sql=True,
        egress_dlp_level="L1",
        no_egress=False,
        columns_json=[
            {"name": "pay_date", "type": "date", "comment": "支付日期"},
            {"name": "city", "type": "varchar", "comment": "城市"},
            {"name": "category", "type": "varchar", "comment": "品类"},
            {"name": "amount", "type": "decimal", "comment": "金额"},
            {"name": "customer_phone", "type": "varchar", "role": "pii", "comment": "手机号"},
        ],
        is_active=True,
    )
    ds_refunds = Dataset(
        domain_id=dom_sales.id,
        datasource_id=ds_src.id,
        code="sales_refunds",
        name="销售退货明细汇总表",
        description="按日汇总各城市各品类退货退款与收入冲减数据",
        source_table="sales_refunds",
        default_time_column="pay_date",
        allow_track2_sql=True,
        egress_dlp_level="L1",
        no_egress=False,
        columns_json=[
            {"name": "pay_date", "type": "date", "comment": "退款日期"},
            {"name": "city", "type": "varchar", "comment": "城市"},
            {"name": "category", "type": "varchar", "comment": "品类"},
            {"name": "refund_amount", "type": "decimal", "comment": "退款金额"},
        ],
        is_active=True,
    )
    ds_secret = Dataset(
        domain_id=dom_fin.id,
        datasource_id=ds_src.id,
        code="fin_secret_pnl",
        name="机密利润表",
        description="禁出网财务利润明细",
        source_table="fin_secret_pnl",
        default_time_column="period_month",
        no_egress=True,
        columns_json=[{"name": "period_month", "type": "date", "comment": "月份"}],
        is_active=True,
    )
    db_session.add_all([ds_orders, ds_refunds, ds_secret])
    await db_session.flush()

    m_rev_cert = Metric(
        dataset_id=ds_orders.id,
        code="net_rev",
        name="净营收",
        description="扣减退款后的核心经营收入指标",
        expression_sql="SUM(amount)",
        status="certified",
        synonyms_json=["收入", "营收"],
    )
    m_rev_dep = Metric(
        dataset_id=ds_orders.id,
        code="legacy_rev",
        name="净营收旧口径",
        description="已废弃的历史收入指标",
        expression_sql="SUM(amount)",
        status="deprecated",
        synonyms_json=["净营收"],
    )
    m_ref = Metric(
        dataset_id=ds_refunds.id,
        code="refund_amt",
        name="售后冲减额",
        description="客诉退回造成的交易冲减",
        expression_sql="SUM(refund_amount)",
        status="certified",
        synonyms_json=["退款", "收入"],
    )
    m_secret = Metric(
        dataset_id=ds_secret.id,
        code="secret_profit",
        name="机密利润",
        description="严禁外发",
        expression_sql="SUM(secret_col)",
        status="certified",
        no_egress=True,
    )
    d_city = Dimension(
        dataset_id=ds_orders.id,
        code="city",
        name="城市",
        column_expr="city",
        value_mode="enum",
        enum_values_json=["上海", "北京"],
    )
    d_time = Dimension(
        dataset_id=ds_orders.id,
        code="pay_date",
        name="支付日期",
        column_expr="pay_date",
        value_mode="time",
        is_time_dimension=True,
        default_time_granularity="day",
        allowed_granularities_json=["day", "month", "year"],
    )
    d_city_ref = Dimension(
        dataset_id=ds_refunds.id,
        code="city",
        name="城市",
        column_expr="city",
        value_mode="enum",
        enum_values_json=["上海", "北京"],
    )
    d_time_ref = Dimension(
        dataset_id=ds_refunds.id,
        code="pay_date",
        name="退款日期",
        column_expr="pay_date",
        value_mode="time",
        is_time_dimension=True,
        default_time_granularity="day",
        allowed_granularities_json=["day", "month", "year"],
    )
    d_phone = Dimension(
        dataset_id=ds_orders.id,
        code="cust_phone",
        name="客户手机",
        column_expr="customer_phone",
        is_sensitive=True,
        no_egress=True,
    )
    r_mand = BusinessRule(
        domain_id=dom_sales.id,
        dataset_id=ds_orders.id,
        code="rule_mand",
        title="默认剔除测试单",
        rule_text="所有销售查询默认剔除测试订单",
        rule_type="default_filter",
        sql_expr="amount > 0",
        priority=5,
        is_active=True,
    )
    g_valid = GoldenSQL(
        dataset_id=ds_orders.id,
        code="gsql_valid",
        question="上月各城市净营收是多少？",
        dialect="sqlite",
        sql_text="SELECT city, SUM(amount) AS net_rev FROM sales_orders GROUP BY city",
        spec_json={
            "dataset": "sales_orders",
            "metrics": ["net_rev"],
            "dimensions": ["city"],
            "filters": [],
            "order_by": [],
            "limit": 100,
        },
        status="verified",
        is_verified=True,
        hit_count=3,
    )
    g_unverified = GoldenSQL(
        dataset_id=ds_orders.id,
        code="gsql_draft",
        question="未审核草稿问答",
        dialect="sqlite",
        sql_text="SELECT * FROM sales_orders",
        status="pending_review",
        is_verified=False,
    )
    g_ref = GoldenSQL(
        dataset_id=ds_refunds.id,
        code="gsql_ref",
        question="上月各城市退款收入冲减趋势汇总是多少？",
        dialect="sqlite",
        sql_text="SELECT city, SUM(refund_amount) AS refund_amt FROM sales_refunds GROUP BY city",
        spec_json={
            "dataset": "sales_refunds",
            "metrics": ["refund_amt"],
            "dimensions": ["city"],
            "filters": [],
            "order_by": [],
            "limit": 100,
        },
        status="verified",
        is_verified=True,
        hit_count=2,
    )
    db_session.add_all(
        [
            m_rev_cert,
            m_rev_dep,
            m_ref,
            m_secret,
            d_city,
            d_time,
            d_city_ref,
            d_time_ref,
            d_phone,
            r_mand,
            g_valid,
            g_ref,
            g_unverified,
        ]
    )
    from tests.access_helpers import grant_dataset_policy

    for ds in (ds_orders, ds_refunds):
        await grant_dataset_policy(
            db_session,
            tenant_id=ds.tenant_id,
            role_name="admin",
            dataset=ds,
            column_overrides={"customer_phone": "deny"} if ds == ds_orders else {},
        )
    await db_session.commit()
    return {
        "datasource": ds_src,
        "dom_sales": dom_sales,
        "dom_fin": dom_fin,
        "ds_orders": ds_orders,
        "ds_refunds": ds_refunds,
        "ds_secret": ds_secret,
        "m_rev_cert": m_rev_cert,
        "m_rev_dep": m_rev_dep,
        "m_ref": m_ref,
        "d_phone": d_phone,
        "r_mand": r_mand,
        "g_valid": g_valid,
        "g_unverified": g_unverified,
    }


# ---------------------------------------------------------------------------
# 4. Index build, idempotent incremental sync, invalidation & profile isolation
# ---------------------------------------------------------------------------
async def test_index_lifecycle_invalidation_and_profile_isolation(
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    fx = await _seed_two_sales_datasets(db_session)
    admin_ctx = UserSecurityContext(
        user_id=uuid.UUID(str(seeded_users["admin"]["id"])),
        username="admin",
        email="admin@example.com",
        roles=["admin"],
        tier="admin",
        can_export=True,
        capabilities=["governance:manage", "semantic:read", "semantic:manage"],
        allowed_domain_ids=[fx["dom_sales"].id, fx["dom_fin"].id],
    )

    # Compliant document builders skip no_egress/sensitive/unverified/PII
    assert (
        build_metric_document(
            Metric(
                id=uuid.uuid4(),
                dataset_id=fx["ds_orders"].id,
                code="sec",
                name="机密",
                expression_sql="SUM(secret_col)",
                compute_mode="sql",
                status="certified",
                no_egress=True,
                is_active=True,
            ),
            ds=fx["ds_orders"],
            domain=fx["dom_sales"],
            for_external=True,
        ).skip_reason
        == "no_egress_policy"
    )
    assert (
        build_dimension_document(
            fx["d_phone"], ds=fx["ds_orders"], domain=fx["dom_sales"], for_external=True
        ).skip_reason
        == "no_egress_or_sensitive"
    )
    assert (
        build_golden_document(
            fx["g_unverified"], ds=fx["ds_orders"], domain=fx["dom_sales"], for_external=False
        ).skip_reason
        == "unverified_or_ineligible"
    )

    # Build index with external SiliconFlow 1024-dim profile (mock transport)
    calls_1024: list[dict[str, Any]] = []
    s_1024 = _make_settings(
        embedding_provider="siliconflow",
        embedding_model="Qwen/Qwen3-Embedding-4B",
        embedding_model_version="v1",
        embedding_dim=1024,
        embedding_allow_external=True,
        siliconflow_api_key="sf-fake-1024-key",
    )
    t_1024 = _make_mock_embedding_transport(
        1024,
        keyword_basis={
            "售后冲减额": _unit_vec(1024, 9),
            "净营收": _unit_vec(1024, 1),
        },
        recorded_calls=calls_1024,
    )
    _, prov_1024, err_1024, _ = resolve_embedding_provider(s_1024, transport=t_1024)
    assert err_1024 is None and prov_1024 is not None

    indexer_1024 = SemanticEmbeddingIndexer(session=db_session, provider=prov_1024)
    rep_build = await indexer_1024.sync(mode="build")
    assert rep_build.status == "ready"
    assert rep_build.embedded_count > 0
    assert rep_build.skipped_no_egress >= 2  # fin_secret_pnl + m_secret + d_phone

    # No PII column / secret dataset text ever left in outbound payload!
    sent_texts = " ".join(" ".join(c["body"]["input"]) for c in calls_1024)
    assert "机密利润" not in sent_texts
    assert "customer_phone" not in sent_texts

    # Repeatable incremental sync makes ZERO extra API calls!
    calls_before = len(calls_1024)
    rep_inc = await indexer_1024.sync(mode="incremental")
    assert rep_inc.embedded_count == 0
    assert rep_inc.skipped_unchanged == rep_build.embedded_count
    assert len(calls_1024) == calls_before

    # Model/dimension switch (768-dim local profile) is strictly ISOLATED from 1024-dim!
    calls_768: list[dict[str, Any]] = []
    s_768 = _make_settings(
        embedding_provider="local_openai_compatible",
        embedding_api_base_url="http://127.0.0.1:11434/v1",
        embedding_model="bge-m3",
        embedding_model_version="v2",
        embedding_dim=768,
        embedding_allow_external=False,
    )
    t_768 = _make_mock_embedding_transport(
        768,
        keyword_basis={"售后冲减额": _unit_vec(768, 5)},
        recorded_calls=calls_768,
    )
    _, prov_768, err_768, _ = resolve_embedding_provider(s_768, transport=t_768)
    assert err_768 is None and prov_768 is not None
    rep_768 = await SemanticEmbeddingIndexer(session=db_session, provider=prov_768).sync(
        mode="rebuild", deactivate_other_profiles=True
    )
    assert rep_768.status == "ready"
    profiles = (await db_session.execute(select(SemanticEmbeddingProfile))).scalars().all()
    assert len(profiles) == 2
    by_dim = {p.dimension: p for p in profiles}
    assert by_dim[1024].is_active is False
    assert by_dim[768].is_active is True

    # Updating a metric via SemanticService marks its embeddings stale
    sem_svc = SemanticService(SemanticRepository(db_session))
    await sem_svc.update_metric(
        fx["m_rev_cert"].id, MetricUpdate(description="更新后的收入口径描述"), admin_ctx
    )
    rows_m = (
        (
            await db_session.execute(
                select(SemanticEmbedding).where(
                    SemanticEmbedding.entity_type == "metric",
                    SemanticEmbedding.entity_id == fx["m_rev_cert"].id,
                )
            )
        )
        .scalars()
        .all()
    )
    assert all(r.status == "stale" for r in rows_m)

    # Disabling a dataset invalidates and wipes vectors
    await sem_svc.update_dataset(fx["ds_refunds"].id, DatasetUpdate(is_active=False), admin_ctx)
    rows_ds = (
        (
            await db_session.execute(
                select(SemanticEmbedding).where(SemanticEmbedding.dataset_id == fx["ds_refunds"].id)
            )
        )
        .scalars()
        .all()
    )
    assert rows_ds and all(r.status == "invalidated" and r.embedding is None for r in rows_ds)

    # Manual invalidation helper works across all profiles
    affected = await invalidate_entity_embeddings(
        db_session, entity_type="metric", entity_id=fx["m_rev_cert"].id
    )
    assert affected == 2

    # Safe status endpoint output contains ZERO keys and ZERO raw vectors
    status_out = await get_embedding_index_status(db_session, s_1024)
    assert status_out["configured"] is True
    assert "sf-fake-1024-key" not in json.dumps(status_out)
    assert "embedding" not in json.dumps(status_out["active_profile"])


# ---------------------------------------------------------------------------
# 5. Pre-filtered 3-channel hybrid search, RRF fusion, business rerank & degradation
# ---------------------------------------------------------------------------
async def test_hybrid_search_rrf_vector_only_and_degradation_reasons(
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    fx = await _seed_two_sales_datasets(db_session)
    allowed_domains = {fx["dom_sales"].id}
    allowed_ds = {fx["datasource"].id}

    # (a) Unconfigured -> fallback to text with real EMBEDDING_DISABLED reason
    res_off = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="净营收", top_k=10),
        allowed_domain_ids=allowed_domains,
        allowed_datasource_ids=allowed_ds,
        settings=_make_settings(),
    )
    assert res_off.vector_status == "fallback_text"
    assert res_off.degradation_reason == "EMBEDDING_DISABLED"
    assert res_off.fusion_summary["method"] == "rrf"
    # Certified metric outranks deprecated duplicate via business reranking!
    m_hits = [h for h in res_off.hits if h.entity_type == "metric"]
    assert m_hits[0].code == "net_rev"
    assert m_hits[0].metadata.get("rerank_delta", 0) > 0
    # Unauthorized domain / unverified golden SQL strictly excluded!
    assert all(h.domain_id == fx["dom_sales"].id for h in res_off.hits)
    assert all(h.code != "gsql_draft" for h in res_off.hits)

    # (b) Configured but index NOT ready -> skips query call, reports EMBEDDING_INDEX_NOT_READY
    calls_empty: list[dict[str, Any]] = []
    s_local = _make_settings(
        embedding_provider="local_openai_compatible",
        embedding_api_base_url="http://127.0.0.1:11434/v1",
        embedding_model="bge-m3",
        embedding_dim=1024,
    )
    _, prov_empty, _, _ = resolve_embedding_provider(
        s_local,
        transport=_make_mock_embedding_transport(
            1024, keyword_basis={}, recorded_calls=calls_empty
        ),
    )
    assert prov_empty is not None
    res_not_ready = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="净营收", top_k=10),
        allowed_domain_ids=allowed_domains,
        allowed_datasource_ids=allowed_ds,
        embedding_provider=prov_empty,
    )
    assert res_not_ready.degradation_reason == "EMBEDDING_INDEX_NOT_READY"
    assert len(calls_empty) == 0  # never called API when index empty!

    # (c) Index ready: zero-lexical query "买家退单亏损" matches "售后冲减额" via VECTOR channel!
    v_refund = _unit_vec(1024, 42)
    t_ready = _make_mock_embedding_transport(
        1024,
        keyword_basis={
            "售后冲减额": v_refund,
            "买家退单亏损": v_refund,
        },
    )
    _, prov_ready, _, _ = resolve_embedding_provider(s_local, transport=t_ready)
    assert prov_ready is not None
    await SemanticEmbeddingIndexer(session=db_session, provider=prov_ready).sync(mode="build")

    res_vec = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="买家退单亏损", top_k=10),
        allowed_domain_ids=allowed_domains,
        allowed_datasource_ids=allowed_ds,
        per_type_limits={
            "dataset": 5,
            "metric": 5,
            "dimension": 5,
            "business_rule": 5,
            "golden_sql": 5,
        },
        embedding_provider=prov_ready,
    )
    assert res_vec.vector_status == "used"
    assert res_vec.backend == "hybrid"
    ref_hit = next(h for h in res_vec.hits if h.code == "refund_amt")
    assert ref_hit.match_source == "vector"
    assert ref_hit.metadata["fusion_method"] == "rrf"
    assert "vector" in ref_hit.metadata["channel_ranks"]
    assert ref_hit.metadata["rrf_score"] > 0

    # (d) no_egress domain skips external embedding completely with NO_EGRESS_POLICY
    s_sf = _make_settings(
        embedding_provider="siliconflow",
        embedding_model="Qwen/Qwen3-Embedding-4B",
        embedding_dim=1024,
        embedding_allow_external=True,
        siliconflow_api_key="sf-fake-key",
    )
    calls_noeg: list[dict[str, Any]] = []
    _, prov_sf, _, _ = resolve_embedding_provider(
        s_sf,
        transport=_make_mock_embedding_transport(1024, keyword_basis={}, recorded_calls=calls_noeg),
    )
    assert prov_sf is not None
    res_noeg = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="机密利润", domain_id=fx["dom_fin"].id, top_k=5),
        allowed_domain_ids={fx["dom_fin"].id},
        allowed_datasource_ids=allowed_ds,
        embedding_provider=prov_sf,
    )
    assert res_noeg.degradation_reason == "NO_EGRESS_POLICY"
    assert len(calls_noeg) == 0

    # (e) Vector timeout gracefully falls back to text and exposes real EMBEDDING_TIMEOUT
    _, prov_timeout, _, _ = resolve_embedding_provider(
        _make_settings(
            embedding_provider="local_openai_compatible",
            embedding_api_base_url="http://127.0.0.1:11434/v1",
            embedding_model="bge-m3",
            embedding_dim=1024,
            embedding_max_retries=0,
        ),
        transport=_make_mock_embedding_transport(1024, keyword_basis={}, raise_timeout=True),
    )
    assert prov_timeout is not None
    res_to = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="净营收", top_k=5),
        allowed_domain_ids=allowed_domains,
        allowed_datasource_ids=allowed_ds,
        embedding_provider=prov_timeout,
    )
    assert res_to.vector_status == "fallback_text"
    assert res_to.degradation_reason == "EMBEDDING_TIMEOUT"
    assert any(h.code == "net_rev" for h in res_to.hits)

    # (f) Context builder preserves mandatory rule, default_time_column, & golden SQL validation
    ctx = build_planner_context(
        mode="track1",
        question="上月各城市净营收是多少？",
        dataset=fx["ds_orders"],
        metrics=[fx["m_rev_cert"], fx["m_rev_dep"]],
        dimensions=[],
        rules=[fx["r_mand"]],
        golden_sqls=[fx["g_valid"], fx["g_unverified"]],
        restricted_columns={"customer_phone"},
        metric_hits=[h for h in res_off.hits if h.entity_type == "metric"],
        golden_hits=[h for h in res_off.hits if h.entity_type == "golden_sql"],
        dialect="sqlite",
    )
    assert any(r.code == "rule_mand" for r in ctx.rules)
    assert any(c["name"] == "pay_date" for c in ctx.columns)
    assert all(c["name"] != "customer_phone" for c in ctx.columns)
    assert len(ctx.golden_examples) == 1


# ---------------------------------------------------------------------------
# 6. Bounded LLM-assisted table selection & nested trace RBAC redaction
# ---------------------------------------------------------------------------
async def test_bounded_llm_table_selection_and_nested_trace(
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    fx = await _seed_two_sales_datasets(db_session)
    admin_ctx = UserSecurityContext(
        user_id=uuid.UUID(str(seeded_users["admin"]["id"])),
        username="admin",
        email="admin@example.com",
        roles=["admin"],
        allowed_domain_ids=[fx["dom_sales"].id],
    )
    viewer_ctx = UserSecurityContext(
        user_id=uuid.UUID(str(seeded_users["viewer"]["id"])),
        username="viewer",
        email="viewer@example.com",
        roles=["viewer"],
        allowed_domain_ids=[fx["dom_sales"].id],
    )
    allowed_ds, ds_stats = await load_authorized_datasources(db_session, user_ctx=admin_ctx)

    # (a) Simple close-score query -> MUST NOT call selector LLM (0 extra calls)
    simple_q = "收入"
    s_hits = (
        await hybrid_search(
            db_session,
            SemanticSearchRequest(query=simple_q, top_k=10),
            allowed_domain_ids={fx["dom_sales"].id},
            allowed_datasource_ids=allowed_ds,
            settings=_make_settings(),
        )
    ).hits
    selector_calls = 0

    async def _fake_cb(
        cands: list[dict[str, Any]],
        sigs: dict[str, Any],
        refs: list[str],
        dlp: str,
        doms: list[uuid.UUID],
        dsets: list[uuid.UUID],
    ) -> tuple[TableSelectionLLMOutput | None, str | None, str | None]:
        nonlocal selector_calls
        selector_calls += 1
        return (
            TableSelectionLLMOutput(
                decision="select",
                selected_dataset_code="sales_orders",
                confidence=0.91,
                reason="字段与净营收更匹配",
            ),
            None,
            None,
        )

    sel_simple = await select_candidate_table(
        db_session,
        question=simple_q,
        hits=s_hits,
        open_entity_dataset_ids=set(),
        user_ctx=admin_ctx,
        domain_obj=fx["dom_sales"],
        datasource_id=None,
        allowed_datasource_ids=allowed_ds,
        anchored_table=None,
        dataset_ref=None,
        default_dataset_id=None,
        ds_filter_stats=ds_stats,
        llm_assist_enabled=True,
        llm_selector_callback=_fake_cb,
    )
    assert selector_calls == 0
    assert sel_simple.llm_assist.triggered is False
    assert sel_simple.llm_assist.skipped_reason == "simple_query"

    # (b) Explicit anchor overrides everything -> 0 selector LLM calls
    sel_anchor = await select_candidate_table(
        db_session,
        question="对比近30天各城市各品类按日收入趋势",
        hits=s_hits,
        open_entity_dataset_ids=set(),
        user_ctx=admin_ctx,
        domain_obj=fx["dom_sales"],
        datasource_id=None,
        allowed_datasource_ids=allowed_ds,
        anchored_table="sales_refunds",
        dataset_ref=None,
        default_dataset_id=None,
        llm_assist_enabled=True,
        llm_selector_callback=_fake_cb,
    )
    assert selector_calls == 0
    assert sel_anchor.branch == "explicit_anchored_table"
    assert sel_anchor.selected_bundle is not None
    assert sel_anchor.selected_bundle.dataset.code == "sales_refunds"

    # (c) Complex close-score query -> triggers bounded LLM; valid in-candidate choice accepted
    complex_q = "对比上月各城市各品类按日收入趋势以及汇总"
    c_hits = (
        await hybrid_search(
            db_session,
            SemanticSearchRequest(query=complex_q, top_k=10),
            allowed_domain_ids={fx["dom_sales"].id},
            allowed_datasource_ids=allowed_ds,
            settings=_make_settings(),
        )
    ).hits
    sel_complex = await select_candidate_table(
        db_session,
        question=complex_q,
        hits=c_hits,
        open_entity_dataset_ids=set(),
        user_ctx=admin_ctx,
        domain_obj=fx["dom_sales"],
        datasource_id=None,
        allowed_datasource_ids=allowed_ds,
        anchored_table=None,
        dataset_ref=None,
        default_dataset_id=None,
        llm_assist_enabled=True,
        llm_selector_callback=_fake_cb,
    )
    assert selector_calls == 1
    assert sel_complex.llm_assist.triggered is True
    assert sel_complex.llm_assist.validation_passed is True
    assert sel_complex.branch == "llm_assisted_selection"
    assert sel_complex.selected_bundle is not None
    assert sel_complex.selected_bundle.dataset.code == "sales_orders"

    # (d) Out-of-scope hallucinated table code rejected -> falls back to clarification
    async def _hallucinated_cb(
        cands: list[dict[str, Any]],
        sigs: dict[str, Any],
        refs: list[str],
        dlp: str,
        doms: list[uuid.UUID],
        dsets: list[uuid.UUID],
    ) -> tuple[TableSelectionLLMOutput | None, str | None, str | None]:
        return (
            TableSelectionLLMOutput(
                decision="select",
                selected_dataset_code="fin_secret_pnl",
                confidence=0.99,
                reason="越权幻觉表",
            ),
            None,
            None,
        )

    sel_hall = await select_candidate_table(
        db_session,
        question=complex_q,
        hits=c_hits,
        open_entity_dataset_ids=set(),
        user_ctx=admin_ctx,
        domain_obj=fx["dom_sales"],
        datasource_id=None,
        allowed_datasource_ids=allowed_ds,
        anchored_table=None,
        dataset_ref=None,
        default_dataset_id=None,
        llm_assist_enabled=True,
        llm_selector_callback=_hallucinated_cb,
    )
    assert sel_hall.llm_assist.validation_passed is False
    assert sel_hall.llm_assist.rejected_reason == "candidate_out_of_scope"
    assert sel_hall.branch == "clarification_competing"
    assert sel_hall.clarification is not None

    # (e) End-to-end orchestrator nested spans & RBAC redaction + raw vector/key scrub
    def _llm_handler(req: LLMRequest) -> LLMResponse:
        sys_txt = str(req.messages[0]["content"])
        if "受限单表选表器" in sys_txt:
            assert "customer_phone" not in json.dumps(req.messages)
            payload = {
                "decision": "select",
                "selected_dataset_code": "sales_orders",
                "confidence": 0.92,
                "reason": "命中净营收与城市维度",
            }
        else:
            payload = {
                "dataset": "sales_orders",
                "metrics": ["net_rev"],
                "dimensions": ["city"],
                "filters": [],
                "time_range": {"column": "pay_date", "relative": "last_month"},
                "order_by": [],
                "limit": 100,
            }
        return LLMResponse(
            provider="mock",
            model="mock-model",
            content=json.dumps(payload, ensure_ascii=False),
            parsed_json=payload,
            prompt_tokens=20,
            completion_tokens=15,
            latency_ms=3,
        )

    mock_llm = MockTestProvider(handler=_llm_handler)
    s_orch = _make_settings(
        llm_provider="mock",
        embedding_provider="disabled",
        table_selector_llm_enabled=True,
    )
    gw = LLMGateway(settings=s_orch, session=db_session, provider=mock_llm, auto_commit=False)
    orch = NL2SQLOrchestrator(
        session=db_session,
        connector_resolver=lambda _ds: _DummyConnector(),
        llm_gateway=gw,
        llm_configured=True,
        sql_model="mock-model",
        settings=s_orch,
    )
    events = [
        e
        async for e in orch.stream_ask(
            question=complex_q,
            user_ctx=admin_ctx,
            domain_code="sales",
        )
    ]
    done = next(e for e in events if e.event == "done")
    assert done.query_trace_id is not None
    tid = uuid.UUID(done.query_trace_id)

    tr = await db_session.get(QueryTrace, tid)
    assert tr is not None
    steps = list(
        (
            await db_session.execute(
                select(QueryTraceStep)
                .where(QueryTraceStep.query_trace_id == tid)
                .order_by(QueryTraceStep.step_order.asc())
            )
        ).scalars()
    )
    stages = [s.stage for s in steps]
    assert "retrieve" in stages
    assert stages.count("retrieve_channel") == 3
    assert "retrieve_fusion" in stages
    assert "table_selection" in stages
    assert "table_selection_llm" in stages

    # Inject synthetic forbidden keys to prove projection scrubs vectors & API keys even for admin
    ret_step = next(s for s in steps if s.stage == "retrieve")
    ret_step.output_payload_json = {
        **(ret_step.output_payload_json or {}),
        "raw_vector": [0.1, 0.2, 0.3],
        "siliconflow_api_key": "sf-must-never-appear",
    }
    await db_session.flush()

    admin_view = project_trace_detail(
        tr, user_name="admin", steps=steps, egress_audits=[], include_dev=True
    )
    admin_json = admin_view.model_dump_json()
    assert "sf-must-never-appear" not in admin_json
    assert "[0.1,0.2,0.3]" not in admin_json
    assert "EMBEDDING_DISABLED" in admin_json

    viewer_view = project_trace_detail(
        tr, user_name="viewer", steps=steps, egress_audits=[], include_dev=False
    )
    viewer_json = viewer_view.model_dump_json()
    assert "sales_orders" not in viewer_json
    assert "retrieve_fusion" in viewer_json or all(
        st.output_payload is None and st.input_payload is None for st in viewer_view.steps
    )
    assert all(st.output_payload is None and st.input_payload is None for st in viewer_view.steps)
    assert viewer_ctx.has_role("viewer")
    _ = sqlite3.sqlite_version
