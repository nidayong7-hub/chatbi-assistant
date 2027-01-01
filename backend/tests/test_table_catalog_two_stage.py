"""Tests for unified table catalog (0009), two-stage retrieval, gating, cold start, & 401/403."""

from __future__ import annotations

import json
import math
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from app.core.config import Settings, get_settings
from app.core.crypto import generate_master_key_b64
from app.db.models.datasources import DataSource
from app.db.models.semantic import (
    BusinessRule,
    Dataset,
    Dimension,
    Domain,
    GoldenSQL,
    Metric,
    TableCatalogEntry,
)
from app.modules.datasources.connectors.base import (
    ColumnMeta,
    ConnectionTestResult,
    ExplainEstimate,
    QueryResult,
    TableMeta,
)
from app.modules.datasources.resolver import get_connector_resolver
from app.modules.datasources.service import encrypt_credentials
from app.modules.llm_gateway.gateway import LLMGateway
from app.modules.llm_gateway.providers import LLMRequest, LLMResponse
from app.modules.nl2sql.cold_start import _score as cold_start_score
from app.modules.nl2sql.cold_start import resolve_cold_start
from app.modules.nl2sql.orchestrator import NL2SQLOrchestrator
from app.modules.nl2sql.table_catalog_retrieval import (
    check_core_term_coverage,
    extract_core_business_terms,
    run_stage1_catalog_retrieval,
)
from app.modules.nl2sql.table_selector import load_authorized_datasources, select_candidate_table
from app.modules.query_guard import UserSecurityContext
from app.modules.semantic.catalog import (
    TableCatalogDescriptionImportRequest,
    TableCatalogDescriptionItem,
    import_table_catalog_descriptions,
    sync_table_catalog,
)
from app.modules.semantic.embeddings.indexer import SemanticEmbeddingIndexer
from app.modules.semantic.embeddings.provider import resolve_embedding_provider
from app.modules.semantic.retrieval import hybrid_search
from app.modules.semantic.schemas import SemanticSearchHit, SemanticSearchRequest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from tests.access_helpers import grant_dataset_policy


class _FakeConnector:
    def __init__(self, tables: list[TableMeta], dialect: str = "postgresql") -> None:
        self._tables = tables
        self._dialect = dialect

    @property
    def dialect(self) -> str:
        return self._dialect

    async def test_connection(self) -> ConnectionTestResult:
        return ConnectionTestResult(ok=True, latency_ms=1, is_read_only_verified=True)

    async def list_tables(
        self,
        schema: str | None = None,
        *,
        include_columns: bool = True,
        table_name: str | None = None,
    ) -> list[TableMeta]:
        out: list[TableMeta] = []
        for t in self._tables:
            if schema and t.schema_name != schema:
                continue
            if table_name and t.table_name != table_name:
                continue
            if include_columns:
                out.append(t)
            else:
                out.append(t.model_copy(update={"columns": []}))
        return out

    async def explain_query(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
    ) -> ExplainEstimate:
        return ExplainEstimate(supported=False)

    async def execute_sync(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_seconds: int = 30,
        max_rows: int = 1000,
    ) -> QueryResult:
        return QueryResult(
            columns=["belong_city", "intel_cnt"],
            column_types=["text", "bigint"],
            rows=[["深圳市", 42]],
            row_count=1,
            truncated=False,
            duration_ms=2,
        )

    async def submit_async(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def poll_async(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def fetch_async_result(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def cancel_async(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError


def _unit_vec(dim: int, *weights: tuple[int, float]) -> list[float]:
    v = [0.0] * dim
    for idx, val in weights:
        v[idx % dim] = val
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


def _make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "app_env": "test",
        "database_url": "sqlite+aiosqlite:///:memory:",
        "jwt_secret_key": "test-only-jwt-secret-key-with-sufficient-entropy-123456",
        "credentials_master_key": generate_master_key_b64(),
        "embedding_provider": "disabled",
    }
    base.update(overrides)
    return Settings(**base)


def _mock_emb_transport(
    dim: int,
    text_to_vec: dict[str, list[float]],
    default_vec: list[float] | None = None,
    *,
    force_status: int | None = None,
    recorded_calls: list[dict[str, Any]] | None = None,
) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if recorded_calls is not None:
            recorded_calls.append(body)
        if force_status is not None:
            return httpx.Response(force_status, json={"error": "auth_or_perm_error"})
        inputs = body.get("input", [])
        data = []
        for idx, txt in enumerate(inputs):
            vec = None
            for needle, cand in text_to_vec.items():
                if needle in txt:
                    vec = cand
                    break
            if vec is None:
                vec = default_vec if default_vec is not None else _unit_vec(dim, (idx + 50, 1.0))
            data.append({"index": idx, "embedding": vec})
        return httpx.Response(200, json={"data": data})

    return httpx.MockTransport(_handler)


class _StubLLMProvider:
    name = "stub"

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        return LLMResponse(
            provider="stub",
            model="stub-model",
            content=json.dumps(self._payload, ensure_ascii=False),
            parsed_json=self._payload,
            prompt_tokens=10,
            completion_tokens=10,
            latency_ms=5,
        )


async def _seed_police_and_sales(
    session: AsyncSession,
    settings: Settings,
) -> dict[str, Any]:
    dom_police = (
        await session.execute(select(Domain).where(Domain.code == "case_situation"))
    ).scalar_one_or_none()
    if dom_police is None:
        dom_police = Domain(code="case_situation", name="公安案件态势域", egress_dlp_level="L2")
        session.add(dom_police)
    dom_sales = (
        await session.execute(select(Domain).where(Domain.code == "sales"))
    ).scalar_one_or_none()
    if dom_sales is None:
        dom_sales = Domain(code="sales", name="销售分析域", egress_dlp_level="L1")
        session.add(dom_sales)
    await session.flush()

    src_police_id = uuid.uuid4()
    enc_p, ver_p = encrypt_credentials(settings, src_police_id, {"password": "pw"})
    src_police = DataSource(
        id=src_police_id,
        name="公安案件态势库（PG16 只读）",
        engine_type="postgresql",
        connection_meta_json={"host": "127.0.0.1", "port": 5432, "database": "biz_police"},
        credentials_encrypted=enc_p,
        encryption_key_version=ver_p,
        is_read_only=True,
        is_active=True,
        allow_unmodeled_query=True,
        last_test_status="ok_readonly",
    )
    src_sales_id = uuid.uuid4()
    enc_s, ver_s = encrypt_credentials(settings, src_sales_id, {"password": "pw"})
    src_sales = DataSource(
        id=src_sales_id,
        name="销售业务库（PG16 只读）",
        engine_type="postgresql",
        connection_meta_json={"host": "127.0.0.1", "port": 5432, "database": "biz_sales"},
        credentials_encrypted=enc_s,
        encryption_key_version=ver_s,
        is_read_only=True,
        is_active=True,
        allow_unmodeled_query=True,
        last_test_status="ok_readonly",
    )
    session.add_all([src_police, src_sales])
    await session.flush()

    ds_case = Dataset(
        domain_id=dom_police.id,
        datasource_id=src_police.id,
        code="entity_case",
        name="案件主表（基础表）",
        description="1行1案全量立案数据，不含情报字段。",
        source_schema="public",
        source_table="entity_case",
        default_time_column="case_time",
        is_active=True,
        columns_json=[
            {"name": "case_number", "type": "text", "comment": "案件编号"},
            {"name": "case_time", "type": "date", "comment": "立案日期"},
            {"name": "belong_city", "type": "text", "comment": "所属城市"},
            {"name": "is_theft_case", "type": "boolean", "comment": "是否盗抢案件"},
            {"name": "is_solved", "type": "boolean", "comment": "是否破案"},
            {"name": "secret_phone", "type": "text", "role": "pii", "comment": "敏感电话"},
        ],
    )
    ds_wide_inactive = Dataset(
        domain_id=dom_police.id,
        datasource_id=src_police.id,
        code="vw_clue_intel_task_wide",
        name="线索情报任务处置宽表",
        description="已停用宽表",
        source_schema="public",
        source_table="vw_clue_intel_task_wide",
        default_time_column="create_time",
        is_active=False,
        columns_json=[{"name": "intel_id", "type": "text", "comment": "情报ID"}],
    )
    ds_sales = Dataset(
        domain_id=dom_sales.id,
        datasource_id=src_sales.id,
        code="dws_sales_orders",
        name="销售订单宽表",
        description="销售订单表",
        source_schema="public",
        source_table="dws_sales_orders",
        default_time_column="pay_date",
        is_active=True,
        columns_json=[{"name": "order_id", "type": "text", "comment": "订单ID"}],
    )
    session.add_all([ds_case, ds_wide_inactive, ds_sales])
    await session.flush()

    m_case_cnt = Metric(
        dataset_id=ds_case.id,
        code="case_cnt",
        name="立案数",
        description="统计周期内按案件编号去重后的全部立案总数",
        expression_sql="COUNT(DISTINCT case_number)",
        synonyms_json=["案件数", "案件量", "立案量"],
        status="certified",
        is_active=True,
    )
    m_theft = Metric(
        dataset_id=ds_case.id,
        code="theft_case_cnt",
        name="盗抢案件数",
        description="属于盗抢子类型的去重案件数",
        expression_sql="COUNT(DISTINCT CASE WHEN is_theft_case THEN case_number END)",
        synonyms_json=["盗抢案数"],
        status="certified",
        is_active=True,
    )
    m_rate = Metric(
        dataset_id=ds_case.id,
        code="dedup_clearance_rate",
        name="去重破案率",
        description="去重破案数除以立案数",
        expression_sql="COUNT(DISTINCT case_number)",
        synonyms_json=["破案率", "侦破率"],
        status="certified",
        is_active=True,
    )
    m_intel_inactive = Metric(
        dataset_id=ds_wide_inactive.id,
        code="intel_transfer_case_rate",
        name="情报转案率",
        description="已停用情报指标",
        expression_sql="COUNT(*)",
        status="certified",
        is_active=False,
    )
    m_gmv = Metric(
        dataset_id=ds_sales.id,
        code="gmv",
        name="销售额",
        description="销售订单总金额",
        expression_sql="SUM(amount)",
        synonyms_json=["GMV"],
        status="certified",
        is_active=True,
    )
    session.add_all([m_case_cnt, m_theft, m_rate, m_intel_inactive, m_gmv])

    d_city = Dimension(
        dataset_id=ds_case.id,
        code="belong_city",
        name="所属城市",
        column_expr="belong_city",
        value_mode="enum",
        synonyms_json=["城市", "地市", "地区"],
        is_active=True,
    )
    d_time = Dimension(
        dataset_id=ds_case.id,
        code="case_time",
        name="立案日期",
        column_expr="case_time",
        value_mode="time",
        default_time_granularity="month",
        allowed_granularities_json=["day", "month", "quarter", "year"],
        is_active=True,
    )
    r_mand = BusinessRule(
        domain_id=dom_police.id,
        dataset_id=ds_case.id,
        code="br_case_dedup",
        title="立案按案件编号去重",
        rule_text="按 case_number 去重统计",
        rule_type="metric_policy",
        priority=10,
        is_active=True,
    )
    g_city = GoldenSQL(
        dataset_id=ds_case.id,
        code="gs_case_city",
        question="各城市立案数排名？",
        sql_text=(
            "SELECT belong_city, COUNT(DISTINCT case_number) FROM public.entity_case GROUP BY 1"
        ),
        is_verified=True,
        status="verified",
    )
    session.add_all([d_city, d_time, r_mand, g_city])
    await session.flush()
    await grant_dataset_policy(
        session,
        tenant_id=ds_case.tenant_id,
        role_name="viewer",
        dataset=ds_case,
        mode="all_rows",
        column_overrides={"case_number": "mask_partial"},
    )
    await session.commit()

    police_tables = [
        TableMeta(
            schema_name="public",
            table_name="entity_case",
            table_type="table",
            comment="案件主表（含立案破案模拟扩展口径）",
            columns=[
                ColumnMeta(name="case_number", data_type="text", comment="案件编号"),
                ColumnMeta(name="belong_city", data_type="text", comment="所属城市"),
                ColumnMeta(name="case_time", data_type="date", comment="立案日期"),
                ColumnMeta(name="secret_phone", data_type="text", comment="敏感电话"),
            ],
        ),
        TableMeta(
            schema_name="public",
            table_name="vw_clue_intel_task_wide",
            table_type="view",
            comment="线索情报任务处置宽表",
            columns=[ColumnMeta(name="intel_id", data_type="text", comment="情报ID")],
        ),
        TableMeta(
            schema_name="public",
            table_name="entity_intelligence",
            table_type="table",
            comment="情报主表",
            columns=[
                ColumnMeta(name="id", data_type="text"),
                ColumnMeta(name="belong_city", data_type="text"),
                ColumnMeta(name="create_time", data_type="date"),
                ColumnMeta(name="intel_type", data_type="text"),
            ],
        ),
        TableMeta(
            schema_name="public",
            table_name="entity_clue",
            table_type="table",
            comment="线索主表",
            columns=[
                ColumnMeta(name="clue_id", data_type="text"),
                ColumnMeta(name="belong_district", data_type="text"),
                ColumnMeta(name="create_time", data_type="date"),
            ],
        ),
        TableMeta(
            schema_name="public",
            table_name="rel_clue_intelligence",
            table_type="table",
            comment="线索与情报关系表",
            columns=[
                ColumnMeta(name="clue_id", data_type="text"),
                ColumnMeta(name="intel_id", data_type="text"),
            ],
        ),
    ]
    sales_tables = [
        TableMeta(
            schema_name="public",
            table_name="dws_sales_orders",
            table_type="table",
            comment="销售订单宽表",
            columns=[ColumnMeta(name="order_id", data_type="text", comment="订单ID")],
        )
    ]

    return {
        "dom_police": dom_police,
        "dom_sales": dom_sales,
        "src_police": src_police,
        "src_sales": src_sales,
        "ds_case": ds_case,
        "ds_wide_inactive": ds_wide_inactive,
        "ds_sales": ds_sales,
        "m_case_cnt": m_case_cnt,
        "police_tables": police_tables,
        "sales_tables": sales_tables,
    }


def test_migration_0009_upgrade_and_downgrade_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "mig0009.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    get_settings.cache_clear()
    try:
        cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        command.upgrade(cfg, "0008_semantic_embeddings")
        command.upgrade(cfg, "0009_table_catalog_entries")

        import asyncio

        async def _check() -> None:
            eng = create_async_engine(db_url)
            try:
                async with eng.begin() as conn:
                    tables = await conn.run_sync(lambda sc: inspect(sc).get_table_names())
                    assert "table_catalog_entries" in tables
                    cols = await conn.run_sync(
                        lambda sc: inspect(sc).get_columns("semantic_embeddings")
                    )
                    dom_col = next(c for c in cols if c["name"] == "domain_id")
                    assert dom_col["nullable"] is True
                    await conn.execute(
                        text(
                            "INSERT INTO semantic_embeddings "
                            "(id, entity_type, entity_id, domain_id, provider, model_name, "
                            "model_version, dimension, content_hash, status, no_egress, "
                            "is_sensitive) VALUES "
                            "('00000000000000000000000000000001', 'table_catalog', "
                            "'00000000000000000000000000000002', NULL, 'local', 'm', 'v1', 8, "
                            "'abc', 'ready', 0, 0)"
                        )
                    )
            finally:
                await eng.dispose()

        asyncio.run(_check())

        command.downgrade(cfg, "0008_semantic_embeddings")

        async def _check_down() -> None:
            eng = create_async_engine(db_url)
            try:
                async with eng.begin() as conn:
                    tables = await conn.run_sync(lambda sc: inspect(sc).get_table_names())
                    assert "table_catalog_entries" not in tables
                    cols = await conn.run_sync(
                        lambda sc: inspect(sc).get_columns("semantic_embeddings")
                    )
                    dom_col = next(c for c in cols if c["name"] == "domain_id")
                    assert dom_col["nullable"] is False
            finally:
                await eng.dispose()

        asyncio.run(_check_down())
        command.upgrade(cfg, "0009_table_catalog_entries")
    finally:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        get_settings.cache_clear()


def test_core_business_terms_and_coverage_gate() -> None:
    assert extract_core_business_terms("今年各地市的情报数") == ["情报"]
    assert extract_core_business_terms("今年各区县线索数") == ["线索"]
    assert extract_core_business_terms("今年各城市案件数") == ["案件"]
    assert extract_core_business_terms("本月盗抢破案率") == ["盗抢破案"]
    assert extract_core_business_terms("今年立案数") == ["立案"]

    case_corpus = "案件主表 立案数 盗抢案件数 去重破案率 所属城市 案情分析 不含情报、线索字段。"
    cov, missing, ratio = check_core_term_coverage(["情报"], case_corpus)
    assert cov == []
    assert missing == ["情报"]
    assert ratio == 0.0
    cov_clue, _, ratio_clue = check_core_term_coverage(["线索"], case_corpus)
    assert cov_clue == []
    assert ratio_clue == 0.0

    cov2, _, ratio2 = check_core_term_coverage(["盗抢破案"], case_corpus)
    assert cov2 == ["盗抢破案"]
    assert ratio2 == 1.0


def test_cold_start_chinese_overlapping_bigram_scoring() -> None:
    intel = TableMeta(schema_name="public", table_name="entity_intelligence", comment="情报主表")
    rel = TableMeta(
        schema_name="public", table_name="rel_clue_intelligence", comment="线索与情报关系表"
    )
    s_intel = cold_start_score("今年各地市的情报数", intel)
    s_rel = cold_start_score("今年各地市的情报数", rel)
    assert s_rel > 0.0
    assert s_intel > s_rel
    assert (s_intel - s_rel) > 0.05


async def test_table_catalog_sync_exclusion_import_and_cleanup(
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    fx = await _seed_police_and_sales(db_session, test_settings)
    police_conn = _FakeConnector(list(fx["police_tables"]))
    sales_conn = _FakeConnector(list(fx["sales_tables"]))

    def _resolver(ds: DataSource) -> _FakeConnector:
        return police_conn if ds.id == fx["src_police"].id else sales_conn

    before_ds = len((await db_session.execute(select(Dataset))).scalars().all())
    before_m = len((await db_session.execute(select(Metric))).scalars().all())

    report = await sync_table_catalog(db_session, connector_resolver=_resolver)
    assert report.modeled_created == 2  # entity_case + dws_sales_orders
    assert report.unmodeled_created == 3  # intelligence + clue + rel_clue_intelligence
    assert report.excluded_inactive_dataset == 1  # vw_clue_intel_task_wide excluded!

    # Never auto-create semantic layer rows!
    assert len((await db_session.execute(select(Dataset))).scalars().all()) == before_ds
    assert len((await db_session.execute(select(Metric))).scalars().all()) == before_m

    entries = list((await db_session.execute(select(TableCatalogEntry))).scalars().all())
    by_name = {e.table_name: e for e in entries}
    assert "vw_clue_intel_task_wide" not in by_name
    assert by_name["entity_case"].is_modeled is True
    assert by_name["entity_intelligence"].is_modeled is False
    assert by_name["entity_intelligence"].dataset_id is None
    # PII/CLS columns stripped from entity_case catalog entry
    ec_col_names = {c["name"] for c in by_name["entity_case"].column_comments_json}
    assert "secret_phone" not in ec_col_names
    assert "case_number" not in ec_col_names

    # Idempotent re-sync
    rep2 = await sync_table_catalog(db_session, connector_resolver=_resolver)
    assert rep2.modeled_unchanged == 2
    assert rep2.unmodeled_unchanged == 3

    # Manual description import (dry_run first, then real apply)
    imp_dry = await import_table_catalog_descriptions(
        db_session,
        TableCatalogDescriptionImportRequest(
            format="json",
            dry_run=True,
            entries=[
                TableCatalogDescriptionItem(
                    datasource_id=fx["src_police"].id,
                    schema_name="public",
                    table_name="entity_intelligence",
                    business_description="公安机关收集分析研判的各类治安与案件情报信息。",
                    aliases=["情报表", "情报台账"],
                    sample_questions=["今年各地市的情报数"],
                ),
                TableCatalogDescriptionItem(
                    datasource_id=fx["src_police"].id,
                    schema_name="public",
                    table_name="nonexistent_table",
                    business_description="should fail validation",
                ),
            ],
        ),
    )
    assert imp_dry["matched"] == 1
    assert imp_dry["updated"] == 1
    assert len(imp_dry["errors"]) == 1
    assert by_name["entity_intelligence"].business_description == ""

    imp_real = await import_table_catalog_descriptions(
        db_session,
        TableCatalogDescriptionImportRequest(
            format="yaml",
            dry_run=False,
            content=(
                f"entries:\n"
                f"  - datasource_id: {fx['src_police'].id}\n"
                f"    schema_name: public\n"
                f"    table_name: entity_intelligence\n"
                f"    business_description: 公安机关情报信息汇总\n"
                f"    aliases: [情报表, 情报台账]\n"
            ),
        ),
    )
    assert imp_real["updated"] == 1

    # Drop entity_clue from physical schema & re-sync -> deactivated + preserves manual desc
    police_conn._tables = [t for t in fx["police_tables"] if t.table_name != "entity_clue"]
    rep3 = await sync_table_catalog(db_session, connector_resolver=_resolver)
    assert rep3.deactivated_missing == 1
    await db_session.refresh(by_name["entity_clue"])
    await db_session.refresh(by_name["entity_intelligence"])
    assert by_name["entity_clue"].is_active is False
    assert by_name["entity_intelligence"].business_description == "公安机关情报信息汇总"


@pytest.mark.parametrize(
    ("status_code", "expected_code"),
    [(401, "EMBEDDING_AUTH_ERROR"), (403, "EMBEDDING_FORBIDDEN")],
)
async def test_indexer_short_circuits_first_batch_on_401_403(
    db_session: AsyncSession,
    test_settings: Settings,
    status_code: int,
    expected_code: str,
) -> None:
    await _seed_police_and_sales(db_session, test_settings)
    calls: list[dict[str, Any]] = []
    emb_cfg = _make_settings(
        embedding_provider="siliconflow",
        embedding_model="Qwen/Qwen3-Embedding-4B",
        embedding_dim=8,
        embedding_allow_external=True,
        siliconflow_api_key="sf-fake-test-key",
        embedding_batch_size=2,
        embedding_max_retries=2,
    )
    _, provider, err_code, _ = resolve_embedding_provider(
        emb_cfg,
        transport=_mock_emb_transport(8, {}, force_status=status_code, recorded_calls=calls),
    )
    assert err_code is None and provider is not None
    report = await SemanticEmbeddingIndexer(session=db_session, provider=provider).sync(
        mode="build"
    )
    assert len(calls) == 1  # FIRST batch only; immediate circuit breaker!
    assert report.error_code == expected_code
    assert report.failed_count == report.eligible_count


async def test_weak_vector_anti_inflation_and_configurable_floor(
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    fx = await _seed_police_and_sales(db_session, test_settings)
    # Use public calculations here. The original case_number is masked.
    fx["m_case_cnt"].expression_sql = "COUNT(*)"
    gs_city = (
        await db_session.execute(select(GoldenSQL).where(GoldenSQL.code == "gs_case_city"))
    ).scalar_one()
    gs_city.sql_text = "SELECT belong_city, COUNT(*) FROM public.entity_case GROUP BY 1"
    await db_session.flush()
    dim = 16
    # Construct unit vectors giving exact cosine similarity ~0.50 between query and case_cnt
    v_query = _unit_vec(dim, (0, 1.0))
    v_case = _unit_vec(dim, (0, 0.50), (1, math.sqrt(1.0 - 0.25)))
    v_other = _unit_vec(dim, (2, 1.0))
    emb_cfg = _make_settings(
        embedding_provider="local_openai_compatible",
        embedding_api_base_url="http://127.0.0.1:11434/v1",
        embedding_model="local-test",
        embedding_dim=dim,
        embedding_vector_floor=0.45,
        embedding_reliable_vector_threshold=0.62,
    )
    _, prov, _, _ = resolve_embedding_provider(
        emb_cfg,
        transport=_mock_emb_transport(
            dim,
            {
                "今年各地市的情报数": v_query,
                "立案数": v_case,
            },
            default_vec=v_other,
        ),
    )
    assert prov is not None
    await SemanticEmbeddingIndexer(session=db_session, provider=prov).sync(mode="build")

    # (a) Floor=0.45 allows cosine=0.50 into vector channel, but weak_vector_only suppresses +0.04!
    resp = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="今年各地市的情报数", domain_id=fx["dom_police"].id, top_k=10),
        allowed_domain_ids={fx["dom_police"].id},
        allowed_datasource_ids={fx["src_police"].id},
        settings=emb_cfg,
        embedding_provider=prov,
    )
    case_hit = next(h for h in resp.hits if h.code == "case_cnt")
    assert case_hit.metadata["weak_vector_only"] is True
    assert case_hit.metadata.get("rerank_delta") is None
    assert "fused_base" in case_hit.metadata
    # Verify per-channel matches populated for vector channel (entity_case, gs_case_city, case_cnt
    # all share '立案数' in their mock text so all three tie at cosine=0.50).
    vec_ch = next(c for c in resp.channels if c.channel == "vector")
    assert len(vec_ch.matches) >= 3
    case_vec_match = next(m for m in vec_ch.matches if m["code"] == "case_cnt")
    assert case_vec_match["rank"] in (1, 2, 3)
    assert abs(case_vec_match["raw_score"] - 0.5) < 0.01

    # (b) Floor=0.55 filters out cosine=0.50 completely
    resp_hi = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="今年各地市的情报数", domain_id=fx["dom_police"].id, top_k=10),
        allowed_domain_ids={fx["dom_police"].id},
        allowed_datasource_ids={fx["src_police"].id},
        settings=emb_cfg,
        embedding_provider=prov,
        vector_floor=0.55,
    )
    assert all(h.code != "case_cnt" for h in resp_hi.hits)


async def test_two_stage_selection_eval_suite_and_cold_start_end_to_end(
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    fx = await _seed_police_and_sales(db_session, test_settings)
    police_conn = _FakeConnector(list(fx["police_tables"]))
    sales_conn = _FakeConnector(list(fx["sales_tables"]))

    def _resolver(ds: DataSource) -> _FakeConnector:
        return police_conn if ds.id == fx["src_police"].id else sales_conn

    await sync_table_catalog(db_session, connector_resolver=_resolver)

    dim = 16
    v_q_intel = _unit_vec(dim, (0, 1.0))
    v_case_weak = _unit_vec(dim, (0, 0.50), (1, math.sqrt(0.75)))
    v_other = _unit_vec(dim, (3, 1.0))
    emb_cfg = _make_settings(
        embedding_provider="local_openai_compatible",
        embedding_api_base_url="http://127.0.0.1:11434/v1",
        embedding_model="local-eval",
        embedding_dim=dim,
        embedding_vector_floor=0.45,
        embedding_reliable_vector_threshold=0.62,
    )
    _, prov, _, _ = resolve_embedding_provider(
        emb_cfg,
        transport=_mock_emb_transport(
            dim,
            {
                "今年各地市的情报数": v_q_intel,
                "立案数": v_case_weak,
                "案件主表": v_case_weak,
            },
            default_vec=v_other,
        ),
    )
    assert prov is not None
    await SemanticEmbeddingIndexer(session=db_session, provider=prov).sync(mode="build")

    admin_ctx = UserSecurityContext(
        user_id=uuid.UUID(str(seeded_users["admin"]["id"])),
        username="admin",
        email="admin@example.com",
        roles=["admin"],
        tier="admin",
        can_export=True,
        capabilities=["chat:ask", "chat:unmodeled_query", "trace:read", "trace:view_dev"],
        allowed_domain_ids=[fx["dom_police"].id, fx["dom_sales"].id],
    )
    viewer_ctx = UserSecurityContext(
        user_id=uuid.UUID(str(seeded_users["viewer"]["id"])),
        username="viewer",
        email="viewer@example.com",
        roles=["viewer"],
        allowed_domain_ids=[fx["dom_police"].id],
    )
    allowed_ds, _ = await load_authorized_datasources(db_session, user_ctx=admin_ctx)

    # Case 1 (Positive): 案件/立案/盗抢破案率 -> entity_case (modeled)
    for pos_q in ("今年各城市案件数", "今年立案数", "本月盗抢破案率"):
        st1 = await run_stage1_catalog_retrieval(
            db_session,
            question=pos_q,
            domain_obj=fx["dom_police"],
            allowed_domain_ids={fx["dom_police"].id},
            datasource_id=None,
            allowed_datasource_ids=allowed_ds,
            settings=emb_cfg,
            embedding_provider=prov,
        )
        assert st1.catalog_available is True
        assert st1.preferred_route == "modeled", f"failed for {pos_q}: {st1.to_trace_dict()}"
        assert fx["ds_case"].id in (st1.scoped_dataset_ids or set())

    # Case 2 (Unmodeled): 今年各地市的情报数 -> MUST NOT select entity_case, routes to intelligence
    st1_intel = await run_stage1_catalog_retrieval(
        db_session,
        question="今年各地市的情报数",
        domain_obj=fx["dom_police"],
        allowed_domain_ids={fx["dom_police"].id},
        datasource_id=None,
        allowed_datasource_ids=allowed_ds,
        settings=emb_cfg,
        embedding_provider=prov,
    )
    assert st1_intel.preferred_route == "unmodeled_cold_start"
    assert any(m["table_name"] == "entity_intelligence" for m in st1_intel.unmodeled_matches)
    assert all(c["table_name"] != "vw_clue_intel_task_wide" for c in st1_intel.candidates)

    # Case 3 (Unmodeled): 今年各区县线索数 -> entity_clue
    st1_clue = await run_stage1_catalog_retrieval(
        db_session,
        question="今年各区县线索数",
        domain_obj=fx["dom_police"],
        allowed_domain_ids={fx["dom_police"].id},
        datasource_id=None,
        allowed_datasource_ids=allowed_ds,
        settings=emb_cfg,
        embedding_provider=prov,
    )
    assert st1_clue.preferred_route == "unmodeled_cold_start"
    assert st1_clue.unmodeled_matches[0]["table_name"] == "entity_clue"

    # Case 4 (Cross-domain isolation): police domain never surfaces dws_sales_orders
    assert all(c["table_name"] != "dws_sales_orders" for c in st1_intel.candidates)

    # Case 5 (Cold start domain datasource auto-narrowing with 2 active datasources!)
    cs_res = await resolve_cold_start(
        db_session,
        datasource_id=None,
        domain=fx["dom_police"],
        user_ctx=admin_ctx,
        question="今年各地市的情报数",
        anchored_table=None,
        connector_resolver=_resolver,
    )
    assert not isinstance(cs_res, dict)
    assert cs_res.dataset.source_table == "entity_intelligence"

    # Case 6 (End-to-end Orchestrator): 今年各地市的情报数 -> Track 2 on public.entity_intelligence
    stub_llm = _StubLLMProvider(
        {
            "sql": (
                "SELECT belong_city, COUNT(*) AS intel_cnt "
                "FROM public.entity_intelligence GROUP BY belong_city"
            ),
            "explanation": "按地市统计情报数",
        }
    )
    gw = LLMGateway(
        settings=emb_cfg,
        session=db_session,
        provider=stub_llm,
    )
    orch = NL2SQLOrchestrator(
        session=db_session,
        llm_gateway=gw,
        llm_configured=True,
        sql_model="stub-model",
        connector_resolver=_resolver,
        settings=emb_cfg,
        embedding_provider=prov,
    )
    events = [
        ev
        async for ev in orch.stream_ask(
            question="今年各地市的情报数",
            user_ctx=admin_ctx,
            domain_id=fx["dom_police"].id,
        )
    ]
    done_ev = next(e for e in events if e.event == "done")
    assert done_ev.status == "completed"
    # Verify trace steps contain retrieve_channel matches and selected entity_intelligence
    from app.db.models.audit import QueryTrace, QueryTraceStep

    trace = (
        await db_session.execute(
            select(QueryTrace).where(QueryTrace.id == uuid.UUID(done_ev.query_trace_id))
        )
    ).scalar_one()
    assert trace.track == "track2_sql"
    assert trace.caliber_badge == "unmodeled_sql"
    assert "entity_intelligence" in (trace.generated_sql or "")
    assert "entity_case" not in (trace.generated_sql or "")

    steps = list(
        (
            await db_session.execute(
                select(QueryTraceStep).where(QueryTraceStep.query_trace_id == trace.id)
            )
        )
        .scalars()
        .all()
    )
    kw_step = next(
        s
        for s in steps
        if s.stage == "retrieve_channel" and s.attributes_json.get("channel") == "keyword"
    )
    vec_step = next(
        s
        for s in steps
        if s.stage == "retrieve_channel" and s.attributes_json.get("channel") == "vector"
    )
    assert isinstance(kw_step.output_payload_json, dict)
    assert isinstance(kw_step.output_payload_json.get("matches"), list)
    assert isinstance(vec_step.output_payload_json, dict)
    assert len(vec_step.output_payload_json.get("matches", [])) >= 1
    first_vec_m = vec_step.output_payload_json["matches"][0]
    assert first_vec_m["rank"] == 1
    assert "raw_score" in first_vec_m and "entity_type" in first_vec_m
    ret_step = next(s for s in steps if s.stage == "retrieve")
    two_stage = ret_step.output_payload_json["two_stage_retrieval"]
    assert two_stage["preferred_route"] == "unmodeled_cold_start"
    assert any(
        m.get("table_name") == "entity_intelligence" and m.get("coverage_ratio") == 1.0
        for m in two_stage["unmodeled_matches"]
    )
    # Also confirm keyword channel matches populated when Stage 1 sees literal table/comment term
    st1_kw_check = await run_stage1_catalog_retrieval(
        db_session,
        question="情报主表",
        domain_obj=fx["dom_police"],
        allowed_domain_ids={fx["dom_police"].id},
        datasource_id=None,
        allowed_datasource_ids=allowed_ds,
        settings=emb_cfg,
        embedding_provider=prov,
    )
    kw_ch_check = next(c for c in st1_kw_check.channels if c.channel == "keyword")
    assert any(m["table_name"] == "entity_intelligence" for m in kw_ch_check.matches)

    # Case 7 (Viewer cannot access unmodeled table -> clarification_scope, never mis-queries case!)
    v_events = [
        ev
        async for ev in orch.stream_ask(
            question="今年各地市的情报数",
            user_ctx=viewer_ctx,
            domain_id=fx["dom_police"].id,
        )
    ]
    v_done = next(e for e in v_events if e.event == "done")
    assert v_done.status == "clarification_required"


async def test_multi_table_close_score_triggers_clarification(
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    fx = await _seed_police_and_sales(db_session, test_settings)
    ds_case_alt = Dataset(
        domain_id=fx["dom_police"].id,
        datasource_id=fx["src_police"].id,
        code="entity_case_archive",
        name="案件归档表",
        description="案件归档",
        source_schema="public",
        source_table="entity_case_archive",
        default_time_column="case_time",
        is_active=True,
        columns_json=[{"name": "case_number", "type": "text", "comment": "案件编号"}],
    )
    db_session.add(ds_case_alt)
    await db_session.flush()
    db_session.add(
        Metric(
            dataset_id=ds_case_alt.id,
            code="case_cnt_alt",
            name="立案数",
            description="归档立案数",
            expression_sql="COUNT(DISTINCT case_number)",
            status="certified",
            is_active=True,
        )
    )
    db_session.add(
        Dimension(
            dataset_id=ds_case_alt.id,
            code="belong_city",
            name="所属城市",
            column_expr="belong_city",
            synonyms_json=["地市"],
            is_active=True,
        )
    )
    db_session.add(
        Dimension(
            dataset_id=ds_case_alt.id,
            code="case_time",
            name="立案日期",
            column_expr="case_time",
            value_mode="time",
            default_time_granularity="month",
            allowed_granularities_json=["day", "month", "quarter", "year"],
            is_active=True,
        )
    )
    await db_session.commit()

    admin_ctx = UserSecurityContext(
        user_id=uuid.UUID(str(seeded_users["admin"]["id"])),
        username="admin",
        email="admin@example.com",
        roles=["admin"],
        allowed_domain_ids=[fx["dom_police"].id],
    )
    allowed_ds, _ = await load_authorized_datasources(db_session, user_ctx=admin_ctx)
    s_resp = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="今年各地市立案数", domain_id=fx["dom_police"].id, top_k=10),
        allowed_domain_ids={fx["dom_police"].id},
        allowed_datasource_ids=allowed_ds,
        settings=test_settings,
    )
    # Pin equal lexical metric evidence for both competing fixtures. The database
    # search fixture currently returns only the archive metric, which correctly
    # makes it a clear winner and never reaches the near-tie clarification path.
    metric_hit = next(hit for hit in s_resp.hits if hit.entity_type == "metric")
    s_resp.hits.append(
        SemanticSearchHit(
            entity_type="metric",
            id=fx["m_case_cnt"].id,
            dataset_id=fx["ds_case"].id,
            domain_id=fx["dom_police"].id,
            code=fx["m_case_cnt"].code,
            name=fx["m_case_cnt"].name,
            score=metric_hit.score,
            match_source=metric_hit.match_source,
            snippet=metric_hit.snippet,
            metadata={**metric_hit.metadata, "status": "certified"},
        )
    )
    decision = await select_candidate_table(
        db_session,
        question="今年各地市立案数",
        hits=s_resp.hits,
        open_entity_dataset_ids=set(),
        user_ctx=admin_ctx,
        domain_obj=fx["dom_police"],
        datasource_id=None,
        allowed_datasource_ids=allowed_ds,
        anchored_table=None,
        dataset_ref=None,
        default_dataset_id=None,
        llm_assist_enabled=False,
    )
    assert decision.branch == "clarification_competing"
    assert decision.clarification is not None
    assert len(decision.clarification.options) == 2


async def test_table_catalog_admin_api_rbac(
    test_app: FastAPI,
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    fx = await _seed_police_and_sales(db_session, test_settings)
    police_conn = _FakeConnector(list(fx["police_tables"]))
    sales_conn = _FakeConnector(list(fx["sales_tables"]))
    test_app.dependency_overrides[get_connector_resolver] = lambda: (
        lambda ds: police_conn if ds.id == fx["src_police"].id else sales_conn
    )

    adm_login = await client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": seeded_users["admin"]["password"]},
    )
    adm_hdr = {"Authorization": f"Bearer {adm_login.json()['access_token']}"}
    vw_login = await client.post(
        "/api/v1/auth/login",
        json={"username": "viewer", "password": seeded_users["viewer"]["password"]},
    )
    vw_hdr = {"Authorization": f"Bearer {vw_login.json()['access_token']}"}

    # Viewer forbidden on all table catalog admin APIs
    assert (await client.get("/api/v1/semantic/table-catalog", headers=vw_hdr)).status_code == 403
    assert (
        await client.post("/api/v1/semantic/table-catalog/sync", json={}, headers=vw_hdr)
    ).status_code == 403

    sync_res = await client.post(
        "/api/v1/semantic/table-catalog/sync", json={"dry_run": False}, headers=adm_hdr
    )
    assert sync_res.status_code == 200
    assert sync_res.json()["excluded_inactive_dataset"] == 1

    list_res = await client.get("/api/v1/semantic/table-catalog", headers=adm_hdr)
    assert list_res.status_code == 200
    assert len(list_res.json()) == 5

    imp_res = await client.post(
        "/api/v1/semantic/table-catalog/descriptions/import",
        json={
            "format": "json",
            "dry_run": True,
            "entries": [
                {
                    "datasource_id": str(fx["src_police"].id),
                    "schema_name": "public",
                    "table_name": "entity_intelligence",
                    "aliases": ["情报表"],
                }
            ],
        },
        headers=adm_hdr,
    )
    assert imp_res.status_code == 200
    assert imp_res.json()["matched"] == 1
    test_app.dependency_overrides.pop(get_connector_resolver, None)
