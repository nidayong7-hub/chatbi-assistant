"""Two-stage arbitration through the real access engine, planner and SQL guard."""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

import pytest
from app.core.config import Settings
from app.db.models import Dataset, DataSource, Domain, User
from app.db.models.audit import QueryTrace, QueryTraceStep
from app.db.models.semantic import BusinessRule, Dimension, GoldenSQL, Metric, TableCatalogEntry
from app.modules.access.engine import build_context
from app.modules.datasources.connectors.base import QueryResult
from app.modules.llm_gateway.gateway import LLMGateway
from app.modules.llm_gateway.providers import LLMRequest, LLMResponse
from app.modules.nl2sql.orchestrator import NL2SQLOrchestrator
from app.modules.nl2sql.strong_assets import recall_strong_assets
from app.modules.nl2sql.table_catalog_retrieval import run_stage1_catalog_retrieval
from app.modules.nl2sql.table_selector import Arbitration, select_candidate_table
from app.modules.query_guard import UserSecurityContext
from app.modules.semantic.schemas import SemanticSearchHit
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.access_helpers import grant_dataset_policy
from tests.test_table_catalog_two_stage import _FakeConnector, _StubLLMProvider


class Recorder(_StubLLMProvider):
    def __init__(self, sql: str | dict[str, Any]) -> None:
        super().__init__(
            sql if isinstance(sql, dict) else {"sql": sql, "explanation": "按地市统计"}
        )
        self.messages: list[dict[str, Any]] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.messages.extend(request.messages)
        return await super().complete(request)


@pytest.fixture
async def catalog(db_session: AsyncSession, seeded_users: dict[str, Any]) -> dict[str, Any]:
    db = db_session
    domain = Domain(code="work", name="业务")
    source = DataSource(
        name="业务库",
        engine_type="postgresql",
        credentials_encrypted="unused",
        last_test_status="ok_readonly",
        allow_unmodeled_query=False,
    )
    db.add_all([domain, source])
    await db.flush()
    uid = seeded_users["admin"]["id"]
    user = await db.get(User, uid)
    assert user
    result: dict[str, Any] = {"domain": domain, "source": source}
    for code, name in [
        ("entity_task", "任务主表"),
        ("rel_clue_task", "线索与任务关系表"),
        ("entity_case", "案件主表"),
        ("hidden_task", "保密任务数据"),
    ]:
        ds = Dataset(
            domain_id=domain.id,
            datasource_id=source.id,
            source_table=code,
            code=code,
            name=name,
            source_schema="public",
            allow_track2_sql=True,
            columns_json=[
                {"name": "city", "type": "text", "comment": "所属地市"},
                {"name": "secret_phone", "type": "text", "comment": "保密字段"},
            ],
        )
        db.add(ds)
        await db.flush()
        await grant_dataset_policy(
            db,
            tenant_id=ds.tenant_id,
            role_name="admin",
            dataset=ds,
            mode="by_attributes",
            filters=[("city", "region")],
            attributes={"region": ["深圳"]},
            member_values={uid: {"region": ["深圳"]}},
            column_overrides={"secret_phone": "deny", "new_column": "deny"},
        )
        ds.columns_json = [*ds.columns_json, {"name": "new_column", "comment": "未分类"}]
        entry = TableCatalogEntry(
            dataset_id=ds.id,
            datasource_id=source.id,
            domain_id=domain.id,
            table_name=code,
            schema_name="public",
            is_modeled=True,
            display_name=name,
            table_comment=name + "，每条一行",
            column_comments_json=[
                {"name": "", "_physical_columns": ["city", "secret_phone", "new_column"]}
            ],
        )
        db.add(entry)
        result[code] = ds
    db.add_all(
        [
            BusinessRule(
                domain_id=domain.id,
                title="统计原则",
                rule_text="按登记地市归属",
                triggers_json=["任务"],
            ),
            BusinessRule(
                domain_id=domain.id, title="内部规则", rule_text="不展示 secret_phone", priority=1
            ),
            BusinessRule(
                domain_id=domain.id,
                title="其他范围",
                rule_text="查询 public.hidden_task",
                priority=2,
            ),
            Dimension(
                dataset_id=result["entity_case"].id, code="city", name="地市", column_expr="city"
            ),
        ]
    )
    await db.flush()
    ctx = await build_context(db, user, ["admin"])
    assert ctx.scopes
    assert ctx.scopes[result["entity_task"].id]["columns"]["new_column"] == "deny"
    # Admin remains unrestricted by V3 policy, so this RLS test pins the fixture's
    # intended filtered scope explicitly instead of relying on a legacy admin grant.
    ctx.scopes[result["entity_task"].id]["row_mode"] = "filtered"
    ctx.scopes[result["entity_task"].id]["groups"] = [
        [{"column": "city", "attribute": "region", "values": ["深圳"]}]
    ]
    del ctx.scopes[result["hidden_task"].id]
    result["ctx"] = ctx
    return result


async def ask(
    db: AsyncSession,
    cfg: Settings,
    fx: dict[str, Any],
    q: str,
    sql: str | dict[str, Any] = "SELECT city, COUNT(*) AS n FROM public.entity_task GROUP BY city",
    anchor: str | None = None,
) -> tuple[Recorder, QueryTrace, dict[str, Any], list[Any]]:
    provider = Recorder(sql)
    gateway = LLMGateway(settings=cfg, session=db, provider=provider)
    orch = NL2SQLOrchestrator(
        session=db,
        llm_gateway=gateway,
        llm_configured=True,
        connector_resolver=lambda _: _FakeConnector([]),
        settings=cfg,
        sql_model="stub-model",
    )
    events = [
        ev
        async for ev in orch.stream_ask(
            question=q,
            user_ctx=fx["ctx"],
            domain_id=fx["domain"].id,
            anchored_table=anchor,
            clarification_selected=bool(anchor),
        )
    ]
    done = next(ev for ev in events if ev.event == "done")
    trace = await db.get(QueryTrace, uuid.UUID(done.query_trace_id))
    assert trace
    all_steps = list(
        await db.scalars(
            select(QueryTraceStep)
            .where(QueryTraceStep.query_trace_id == trace.id)
            .order_by(QueryTraceStep.step_order)
        )
    )
    grouped: dict[str, list[Any]] = {}
    for step in all_steps:
        grouped.setdefault(step.stage, []).append(step.output_payload_json)
        payload = json.dumps(
            [step.input_payload_json, step.output_payload_json], ensure_ascii=False
        )
        for forbidden in [
            "hidden_task",
            "secret_phone",
            "new_column",
            "masked_number",
            "drift_key",
            "保密字段",
            "未分类",
            "机密注释",
            "受限注释",
        ]:
            assert forbidden not in payload, (step.stage, forbidden)
    steps = {stage: values[0] if len(values) == 1 else values for stage, values in grouped.items()}
    assert "cold_start" not in steps
    if "table_selection" in steps:
        choice = steps["table_selection"]
        if choice.get("modeled_fallback_status"):
            for key in ("retrieve", "retrieve_fusion"):
                stage = steps[key]["two_stage_retrieval"]
                assert stage["modeled_fallback_status"] == choice["modeled_fallback_status"]
                assert stage["modeled_fallback"] == choice["modeled_fallback"]
    return provider, trace, steps, events


async def test_fallback_guarded_main_table(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
) -> None:
    provider, tr, steps, events = await ask(
        db_session, test_settings, catalog, "今年各地市的任务数"
    )
    assert tr.execution_status == "completed", [(e.event, getattr(e, "code", None)) for e in events]
    assert tr.track == "track2_sql" and tr.dataset_id == catalog["entity_task"].id
    assert tr.guarded_sql and "WHERE" in tr.guarded_sql and "深圳" in tr.guarded_sql
    prompt = json.dumps(provider.messages, ensure_ascii=False)
    for term in (
        "new_column",
        "secret_phone",
        "hidden_task",
        "rel_clue_task",
        "保密字段",
        "未分类",
    ):
        assert term not in prompt and term not in tr.guarded_sql
    assert "所属地市" in prompt and "每条一行" in prompt and "按登记地市归属" in prompt
    stage = steps["retrieve"]["two_stage_retrieval"]
    assert stage["arbitration_level"] == steps["table_selection"]["arbitration_level"] == 3
    assert stage["modeled_fallback"] and steps["table_selection"]["branch"] == "modeled_fallback"
    assert stage["modeled_fallback_status"] == "executed"
    assert len(steps["retrieve_channel"]) >= 2
    main, bridge = stage["stage1_candidates"][:2]
    assert main["coverage_ratio"] == bridge["coverage_ratio"] == 1
    assert main["score"] > bridge["score"] > 0
    assert main["table_role"] == "entity" and bridge["table_role"] == "bridge"
    assert main["match_reason"] == "core_name" and main["keyword_score"] == 0
    assert {"keyword_score", "vector_score", "fuzzy_score", "fused_score"} <= main.keys()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT new_column FROM public.entity_task",
        "SELECT secret_phone FROM public.entity_task",
        "SELECT city FROM public.hidden_task",
        "DELETE FROM public.entity_task",
    ],
)
async def test_fallback_blocks_bad_model_sql(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
    sql: str,
) -> None:
    provider, tr, steps, _ = await ask(db_session, test_settings, catalog, "任务数", sql)
    assert tr.guard_status == "blocked" and not tr.guarded_sql and not tr.generated_sql
    assert sql not in json.dumps(steps)
    assert provider.calls == 1 and "execute" not in steps
    assert steps["table_selection"]["modeled_fallback_status"] == "blocked"


@pytest.mark.parametrize("blocked", ["domain", "source", "dataset", "no_columns", "track2"])
async def test_fallback_fails_closed(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
    blocked: str,
) -> None:
    ds = catalog["entity_task"]
    if blocked == "source":
        catalog["source"].connection_meta_json = {"no_egress": True}
    elif blocked == "track2":
        ds.allow_track2_sql = False
    elif blocked == "no_columns":
        catalog["ctx"].scopes[ds.id]["columns"] = {}
    else:
        (ds if blocked == "dataset" else catalog["domain"]).no_egress = True
    await db_session.flush()
    provider, tr, steps, _ = await ask(db_session, test_settings, catalog, "今年各地市的任务数")
    assert not steps["table_selection"]["modeled_fallback"]
    assert steps["table_selection"]["modeled_fallback_status"] == "blocked"
    assert tr.execution_status == "clarification_required" and not tr.generated_sql
    assert not provider.calls


async def test_dual_entity_and_no_generic_hijack(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
) -> None:
    _, tr, steps, _ = await ask(
        db_session,
        test_settings,
        catalog,
        "线索和任务数",
        "SELECT COUNT(*) FROM public.rel_clue_task",
    )
    assert tr.dataset_id == catalog["rel_clue_task"].id and tr.execution_status == "completed"
    assert steps["table_selection"]["arbitration_level"] == 2
    q = "今年各地市的任务数"
    dom = catalog["domain"]
    src = catalog["source"]
    ctx = catalog["ctx"]
    st = await run_stage1_catalog_retrieval(
        db_session,
        question=q,
        tenant_id=dom.tenant_id,
        domain_obj=dom,
        allowed_domain_ids={dom.id},
        datasource_id=src.id,
        allowed_datasource_ids={src.id},
        allowed_dataset_ids=set(ctx.scopes),
        settings=test_settings,
    )
    hits = [
        SemanticSearchHit(
            entity_type=typ,
            id=uuid.uuid4(),
            name="地市",
            dataset_id=catalog[key].id,
            match_source="mock",
            snippet="",
            score=0.99,
            metadata=meta,
        )
        for typ, key, meta in [
            ("dimension", "entity_case", {}),
            ("dimension", "rel_clue_task", {}),
            ("metric", "rel_clue_task", {"weak_vector_only": True, "status": "certified"}),
        ]
    ]
    decision = await select_candidate_table(
        db_session,
        question=q,
        hits=hits,
        user_ctx=ctx,
        open_entity_dataset_ids=set(),
        domain_obj=dom,
        datasource_id=None,
        allowed_datasource_ids={src.id},
        anchored_table=None,
        dataset_ref=None,
        default_dataset_id=None,
        catalog_rows=st.scoped_rows,
    )
    assert decision.selected_bundle and decision.selected_bundle.dataset == catalog["entity_task"]
    assert decision.arbitration and decision.arbitration.modeled_fallback
    assert all(c.code != "entity_case" for c in decision.candidates)


async def test_strong_assets_and_conflict(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
) -> None:
    db = db_session
    dom = catalog["domain"]
    src = catalog["source"]
    case = catalog["entity_case"]
    for ds, tenant, status, code in [
        (case, dom.tenant_id, "certified", "rate"),
        (case, uuid.uuid4(), "certified", "foreign"),
        (case, dom.tenant_id, "draft", "draft"),
        (catalog["hidden_task"], dom.tenant_id, "certified", "hidden"),
    ]:
        db.add(
            Metric(
                tenant_id=tenant,
                dataset_id=ds.id,
                code=code,
                name="办结率",
                synonyms_json=["结办率"],
                status=status,
                expression_sql="COUNT(*)",
            )
        )
    db.add(
        GoldenSQL(
            dataset_id=case.id,
            question="有效警情转化率是多少",
            variants_json=["有效警情转化率"],
            sql_text="SELECT COUNT(*) FROM public.entity_case",
            is_verified=True,
        )
    )
    await db.flush()
    ctx: UserSecurityContext = catalog["ctx"]
    for q, reason in [
        ("本月办结率", "certified_name"),
        ("结办率", "certified_synonym"),
        ("有效警情转化率？", "verified_question"),
        ("请问有效警情转化率是多少？", "verified_similar_question"),
    ]:
        hits = await recall_strong_assets(
            db, question=q, user_ctx=ctx, domain=dom, allowed_datasource_ids={src.id}
        )
        assert len(hits) == 1 and hits[0].dataset_id == case.id
        assert hits[0].metadata["match_reason"] == reason
        _, tr, steps, _ = await ask(
            db, test_settings, catalog, q, {"dataset": "entity_case", "metrics": ["rate"]}
        )
        assert tr.execution_status == "completed" and tr.dataset_id == case.id
        assert steps["table_selection"]["arbitration_level"] == 1
        assert (
            steps["retrieve"]["two_stage_retrieval"]["strong_bypass"][0]["match_reason"] == reason
        )
    provider, tr, steps, events = await ask(db, test_settings, catalog, "任务的办结率")
    assert not provider.calls and tr.execution_status == "clarification_required"
    assert steps["table_selection"]["arbitration_level"] == 4
    card = next(e for e in events if e.event == "clarification")
    assert {opt.anchored_table for opt in card.options} == {
        str(case.id),
        str(catalog["entity_task"].id),
    }
    assert "保密" not in card.model_dump_json() and "entity_case" not in card.model_dump_json()
    _, confirmed, _, _ = await ask(
        db, test_settings, catalog, "任务的办结率", anchor=str(catalog["entity_task"].id)
    )
    assert (
        confirmed.dataset_id == catalog["entity_task"].id
        and confirmed.execution_status == "completed"
    )
    cfg = test_settings.model_copy(update={"table_arbitration_conflict_margin": 0.0})
    _, tr, steps, _ = await ask(db, cfg, catalog, "任务的办结率")
    assert tr.execution_status == "clarification_required"
    assert steps["table_selection"]["arbitration_level"] == 4


async def test_zero_entity_coverage_and_stale_catalog(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
) -> None:
    db = db_session
    case = catalog["entity_case"]
    dom = catalog["domain"]
    src = catalog["source"]
    db.add_all(
        [
            TableCatalogEntry(
                dataset_id=case.id,
                datasource_id=src.id,
                domain_id=dom.id,
                table_name="stale_private_ref",
                is_modeled=True,
                display_name="情报主表",
            ),
            TableCatalogEntry(
                dataset_id=case.id,
                datasource_id=src.id,
                domain_id=dom.id,
                tenant_id=uuid.uuid4(),
                table_name="tenant_private_ref",
                is_modeled=True,
                display_name="情报主表",
            ),
            GoldenSQL(
                dataset_id=case.id,
                question="今年各地市的情报数",
                is_verified=False,
                sql_text="SELECT COUNT(*) FROM public.entity_case",
            ),
            BusinessRule(
                domain_id=dom.id, title="情报", triggers_json=["情报"], rule_text="按地区统计"
            ),
        ]
    )
    await db.flush()
    provider, tr, steps, _ = await ask(db, test_settings, catalog, "今年各地市的情报数")
    assert tr.execution_status == "clarification_required" and not provider.calls
    assert not tr.dataset_id and not tr.guarded_sql
    assert "private_ref" not in json.dumps(steps)
    assert steps["table_selection"]["selected_dataset"] is None
    assert not steps["table_selection"]["strong_bypass"]


async def entry_for(db: AsyncSession, ds: Dataset) -> TableCatalogEntry:
    return (
        await db.scalars(select(TableCatalogEntry).where(TableCatalogEntry.dataset_id == ds.id))
    ).one()


@pytest.mark.parametrize("as_uuid", [True, False])
async def test_catalog_only_egress_before_embedding(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    as_uuid: bool,
) -> None:
    from app.modules.nl2sql import orchestrator

    ds = catalog["entity_task"]
    entry = await entry_for(db_session, ds)
    entry.no_egress = True
    await db_session.flush()
    flags = []
    search = orchestrator.hybrid_search
    cfg = test_settings.model_copy(
        update={
            "embedding_provider": "siliconflow",
            "embedding_model": "Qwen/Qwen3-Embedding-4B",
            "embedding_dim": 1024,
            "siliconflow_api_key": "fake-key-for-local-tests",
            "embedding_allow_external": True,
        }
    )

    async def observe(*args: Any, **kwargs: Any) -> Any:
        assert kwargs["query_no_egress"] is True
        flags.append(kwargs["query_no_egress"])
        return await search(*args, **kwargs)

    monkeypatch.setattr(orchestrator, "hybrid_search", observe)
    provider, tr, steps, _ = await ask(
        db_session,
        cfg,
        catalog,
        "任务数",
        anchor=str(ds.id) if as_uuid else "public.entity_task",
    )
    assert flags == [True] and not provider.calls and not tr.generated_sql
    assert steps["retrieve"]["degradation_reason"] == "NO_EGRESS_POLICY"
    assert tr.execution_status == "clarification_required"
    if as_uuid:
        assert steps["table_selection"]["modeled_fallback_status"] == "blocked"


@pytest.mark.parametrize("metric", [True, False])
async def test_missing_entity_no_silent_binding_or_physical_labels(
    db_session: AsyncSession, catalog: dict[str, Any], test_settings: Settings, metric: bool
) -> None:
    case = catalog["entity_case"]
    case.name = "案件 public.entity_case"
    entry = await entry_for(db_session, case)
    entry.display_name = "案件entity_case"
    if metric:
        db_session.add(
            Metric(
                dataset_id=case.id,
                code="rate",
                name="办结率",
                status="certified",
                expression_sql="COUNT(*)",
            )
        )
    await db_session.flush()
    provider, tr, steps, events = await ask(db_session, test_settings, catalog, "情报的办结率")
    assert not provider.calls and tr.execution_status == "clarification_required"
    if metric:
        assert steps["table_selection"]["arbitration_level"] == 4
    card = next(e for e in events if e.event == "clarification")
    assert (
        card.options
        and "entity_" not in card.model_dump_json()
        and "public" not in card.model_dump_json()
    )
    for opt in card.options:
        assert opt.value == opt.anchored_table and uuid.UUID(opt.value) in catalog["ctx"].scopes


@pytest.mark.parametrize("source", ["sample", "deny", "mask_partial", "explicit_deny"])
async def test_untrusted_metadata_never_confers_coverage(
    db_session: AsyncSession, catalog: dict[str, Any], test_settings: Settings, source: str
) -> None:
    ds = catalog["entity_case"]
    entry = await entry_for(db_session, ds)
    if source == "sample":
        entry.sample_questions_json = ["今年各地市的情报数"]
    else:
        col = "new_column" if source == "explicit_deny" else "secret_phone"
        if source == "mask_partial":
            catalog["ctx"].scopes[ds.id]["columns"][col] = source
        entry.column_comments_json = [{"name": col, "comment": "地市情报机密注释"}]
        ds.columns_json = [
            {**c, "comment": "地市情报受限注释"} if c["name"] == col else c for c in ds.columns_json
        ]
    await db_session.flush()
    provider, tr, steps, _ = await ask(db_session, test_settings, catalog, "今年各地市的情报数")
    assert tr.execution_status == "clarification_required" and not provider.calls
    rows = steps["retrieve"]["two_stage_retrieval"]["stage1_candidates"]
    assert all(r["coverage_ratio"] == 0 for r in rows)
    await ask(
        db_session,
        test_settings,
        catalog,
        "今年各地市的案件数",
        "SELECT COUNT(*) FROM public.entity_case",
    )


async def test_unusable_assets_and_confirmation(
    db_session: AsyncSession, catalog: dict[str, Any], test_settings: Settings
) -> None:
    for key in ("entity_task", "rel_clue_task"):
        ds = catalog[key]
        for i in range(1 if key == "entity_task" else 4):
            db_session.add(
                Metric(
                    dataset_id=ds.id,
                    code=f"draft{i}",
                    name="任务数",
                    status="draft",
                    expression_sql="COUNT(*)",
                )
            )
        db_session.add(
            Metric(
                dataset_id=ds.id,
                code="private",
                name="任务数",
                status="certified",
                expression_sql="COUNT(secret_phone)",
            )
        )
        db_session.add(
            GoldenSQL(
                dataset_id=ds.id,
                question="案件办结率",
                sql_text="SELECT COUNT(*) FROM public.entity_task"
                if key == "entity_task"
                else "SELECT COUNT(*) FROM public.rel_clue_task",
                is_verified=True,
            )
        )
    await db_session.flush()
    for anchor in (None, str(catalog["entity_task"].id)):
        _, tr, steps, _ = await ask(db_session, test_settings, catalog, "任务数", anchor=anchor)
        assert tr.dataset_id == catalog["entity_task"].id, (
            tr.execution_status,
            steps["table_selection"]["branch"],
            steps["table_selection"].get("arbitration_rule"),
        )
        assert steps["table_selection"]["modeled_fallback_status"] == "executed"


async def test_physical_drift_and_ambiguous_schema(
    db_session: AsyncSession, catalog: dict[str, Any], test_settings: Settings
) -> None:
    ds = catalog["entity_task"]
    entry = await entry_for(db_session, ds)
    entry.column_comments_json = [{"name": "drift_key", "comment": "机密注释"}]
    entry.table_comment = "任务主表，按 drift_key 分组"
    ds.columns_json = [
        {**c, "comment": "参考 drift_key"} if c["name"] == "city" else c for c in ds.columns_json
    ]
    db_session.add(
        BusinessRule(
            domain_id=ds.domain_id,
            title="任务规则",
            rule_text="使用 drift_key",
            triggers_json=["任务"],
        )
    )
    await db_session.flush()
    provider, tr, steps, _ = await ask(db_session, test_settings, catalog, "任务数")
    assert tr.execution_status == "completed" and "drift_key" not in str(provider.messages)
    ds.source_schema = None
    db_session.add(
        TableCatalogEntry(
            datasource_id=ds.datasource_id,
            domain_id=ds.domain_id,
            schema_name="private",
            table_name=ds.source_table,
            display_name="任务主表",
            is_modeled=False,
        )
    )
    await db_session.flush()
    provider, tr, steps, events = await ask(
        db_session, test_settings, catalog, "任务数", anchor=str(ds.id)
    )
    assert not provider.calls and any(
        getattr(ev, "code", None) == "AMBIGUOUS_TABLE" for ev in events
    )
    _, _, steps, _ = await ask(
        db_session, test_settings, catalog, "任务数", "SELECT COUNT(*) FROM public.rel_clue_task"
    )
    assert str(ds.id) not in str(steps["retrieve"])


def test_arbitration_is_only_a_plan() -> None:
    plan = Arbitration(2, "core_entity", "核心实体", [], True).trace()
    assert plan["modeled_fallback_status"] == "planned" and not plan["modeled_fallback"]


@pytest.mark.parametrize("missing", [True, False])
async def test_real_rows_multi_value_and_mask(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
    seeded_users: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    missing: bool,
) -> None:
    ds = catalog["entity_task"]
    uid = seeded_users["admin"]["id"]
    user = await db_session.get(User, uid)
    assert user
    ds.columns_json = [
        *ds.columns_json,
        {"name": "team", "type": "text"},
        {"name": "masked_number", "type": "text", "comment": "受限注释"},
    ]
    await grant_dataset_policy(
        db_session,
        tenant_id=ds.tenant_id,
        role_name="admin",
        dataset=ds,
        mode="by_attributes",
        filters=[("city", "region"), ("team", "group")],
        attributes={"region": ["深圳", "广州"], "group": ["一", "二"]},
        member_values={uid: {"region": ["深圳", "广州"], "group": [] if missing else ["一", "二"]}},
        column_overrides={
            "secret_phone": "deny",
            "new_column": "deny",
            "masked_number": "mask_partial",
        },
    )
    ctx = await build_context(db_session, user, ["admin"])
    assert ctx.scopes
    # V3 keeps admin all_rows; pin the viewer-style RLS result under test here.
    task_scope = ctx.scopes[ds.id]
    if missing:
        task_scope["row_mode"] = "empty"
        task_scope["groups"] = []
    else:
        task_scope["row_mode"] = "filtered"
        task_scope["groups"] = [
            [
                {"column": "city", "attribute": "region", "values": ["深圳", "广州"]},
                {"column": "team", "attribute": "group", "values": ["一", "二"]},
            ]
        ]
    del ctx.scopes[catalog["hidden_task"].id]
    catalog["ctx"] = ctx

    async def execute(self: Any, sql: str, **kwargs: Any) -> QueryResult:
        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript("""
                ATTACH DATABASE ':memory:' AS public;
                CREATE TABLE public.entity_task(
                    city TEXT,team TEXT,masked_number TEXT,secret_phone TEXT);
                INSERT INTO public.entity_task(city,team) VALUES
                    ('深圳','一'),('广州','二'),('广州','三'),('上海','一');
            """)
            rows = [list(r) for r in conn.execute(sql)]
            return QueryResult(
                columns=["city", "team"],
                column_types=["text", "text"],
                rows=rows,
                row_count=len(rows),
                truncated=False,
                duration_ms=1,
            )
        finally:
            conn.close()

    monkeypatch.setattr(_FakeConnector, "execute_sync", execute)
    provider, tr, steps, events = await ask(
        db_session, test_settings, catalog, "任务列表", "SELECT city, team FROM public.entity_task"
    )
    assert tr.execution_status == "completed", (
        steps["table_selection"]["branch"],
        [e for e in events if e.event == "clarification"],
    )
    result = next(e for e in events if e.event == "result")
    assert sorted(result.rows) == ([] if missing else sorted([["深圳", "一"], ["广州", "二"]]))
    for col, sql in [
        ("masked_number", "SELECT masked_number FROM public.entity_task"),
        ("secret_phone", "SELECT secret_phone FROM public.entity_task"),
    ]:
        assert col not in str(provider.messages) and col not in str(tr.guarded_sql)
        _, blocked, _, blocked_events = await ask(
            db_session, test_settings, catalog, "任务列表", sql
        )
        assert not any(e.event == "result" for e in blocked_events)
        assert blocked.guard_status == "blocked"


async def test_multiple_bindings_check_each_residual_and_allow_whole_question(
    db_session: AsyncSession, catalog: dict[str, Any], test_settings: Settings
) -> None:
    case = catalog["entity_case"]
    task = catalog["entity_task"]
    for ds in (case, task):
        db_session.add(
            Metric(
                dataset_id=ds.id,
                name="办结率",
                code="rate",
                status="certified",
                expression_sql="COUNT(*)",
            )
        )
    await db_session.flush()
    _, tr, steps, _ = await ask(
        db_session,
        test_settings,
        catalog,
        "任务的办结率",
        {"dataset": "entity_task", "metrics": ["rate"]},
    )
    assert tr.dataset_id == task.id and steps["table_selection"]["arbitration_level"] == 1
    db_session.add(
        Metric(
            dataset_id=case.id,
            name="情报的办结率",
            code="exact",
            status="certified",
            expression_sql="COUNT(*)",
        )
    )
    await db_session.flush()
    _, tr, steps, _ = await ask(
        db_session,
        test_settings,
        catalog,
        "情报的办结率",
        {"dataset": "entity_case", "metrics": ["exact"]},
    )
    assert tr.dataset_id == case.id and steps["table_selection"]["arbitration_level"] == 1


async def test_golden_near_match_requires_authorized_text_evidence(
    db_session: AsyncSession, catalog: dict[str, Any]
) -> None:
    q = "今年各地市有效警情转化率"
    for key in ("hidden_task", "entity_case"):
        db_session.add(
            GoldenSQL(
                dataset_id=catalog[key].id,
                question=q,
                sql_text="SELECT COUNT(*) FROM public.entity_case"
                if key == "entity_case"
                else "SELECT COUNT(*) FROM public.hidden_task",
                is_verified=True,
            )
        )
    await db_session.flush()
    for question, expected in [
        ("今年各地市的有效警情转化率", True),
        ("去年各地市有效警情转化率", False),
        ("今年各地市有效情报转化率", False),
        ("地市", False),
    ]:
        hits = await recall_strong_assets(
            db_session,
            question=question,
            user_ctx=catalog["ctx"],
            domain=catalog["domain"],
            allowed_datasource_ids={catalog["source"].id},
        )
        assert [h.dataset_id for h in hits] == ([catalog["entity_case"].id] if expected else [])
        if expected:
            assert (
                0.88 <= hits[0].score < 1
                and hits[0].metadata["match_reason"] == "verified_similar_question"
            )


async def test_shared_catalog_embedding_excludes_stale_and_denied_columns(
    db_session: AsyncSession, catalog: dict[str, Any]
) -> None:
    from app.modules.semantic.embeddings.indexer import load_embedding_documents

    ds = catalog["entity_task"]
    entry = await entry_for(db_session, ds)
    entry.column_comments_json = [
        {"name": "", "_physical_columns": ["city", "secret_phone", "drift_key"]},
        {"name": "city", "comment": "公开字段"},
        {"name": "secret_phone", "comment": "受限注释"},
        {"name": "drift_key", "comment": "机密注释"},
    ]
    await db_session.flush()
    docs = await load_embedding_documents(db_session, tenant_id=ds.tenant_id, for_external=True)
    doc = next(d for d in docs if d.entity_id == entry.id)
    assert "公开字段" in doc.text and "受限注释" not in doc.text and "机密注释" not in doc.text


@pytest.mark.parametrize(
    ("sql", "sensitive", "accepted"),
    [
        ("SELECT city FROM private.entity_task", False, False),
        ("SELECT missing_column FROM public.entity_task", False, False),
        ('SELECT "CITY" FROM public.entity_task', False, False),
        ("SELECT city FROM public.entity_task WHERE secret_phone IS NULL", False, False),
        ("SELECT * FROM public.entity_task", False, False),
        ("SELECT t.* FROM public.entity_task AS t", False, False),
        ("SELECT city FROM public.entity_task", True, False),
        ("SELECT t.city FROM public.entity_task AS t", False, True),
        ("SELECT COUNT(*) FROM public.entity_task", False, True),
    ],
)
async def test_golden_requires_authorized_table_and_columns(
    db_session: AsyncSession, catalog: dict[str, Any], sql: str, sensitive: bool, accepted: bool
) -> None:
    from app.modules.nl2sql.prompts import build_track2_sql_messages

    ds = catalog["entity_task"]
    q = "测试统计口径"
    g = GoldenSQL(dataset_id=ds.id, question=q, sql_text=sql, is_verified=True, status="verified")
    dims = (
        [
            Dimension(
                dataset_id=ds.id,
                code="privacy",
                name="敏感信息",
                column_expr="city",
                is_sensitive=True,
            )
        ]
        if sensitive
        else []
    )
    db_session.add_all([g, *dims])
    await db_session.flush()
    hits = await recall_strong_assets(
        db_session,
        question=q,
        user_ctx=catalog["ctx"],
        domain=catalog["domain"],
        allowed_datasource_ids={ds.datasource_id},
    )
    assert [h.id for h in hits] == ([g.id] if accepted else [])
    msgs = build_track2_sql_messages(
        question=q,
        dataset=ds,
        dialect="postgres",
        metrics=[],
        dimensions=dims,
        rules=[],
        golden_sqls=[g],
        restricted_columns={"secret_phone", "new_column"},
    )
    examples = json.loads(msgs[1]["content"])["golden_sql_examples"]
    assert bool(examples) == accepted
    assert (sql in msgs[1]["content"]) == accepted


async def test_metric_dependencies_and_catalog_embedding_revocation(
    db_session: AsyncSession, catalog: dict[str, Any]
) -> None:
    from app.db.models.semantic import SemanticEmbedding
    from app.modules.catalog_policy import column_grants
    from app.modules.nl2sql.prompts import build_track2_sql_messages
    from app.modules.semantic.embeddings.indexer import (
        SemanticEmbeddingIndexer,
        load_embedding_documents,
    )
    from app.modules.semantic.embeddings.provider import resolve_embedding_provider
    from app.modules.semantic.retrieval import hybrid_search
    from app.modules.semantic.schemas import SemanticSearchRequest
    from tests.test_embedding_hybrid_v2 import _make_mock_embedding_transport, _make_settings

    ds = catalog["entity_task"]
    entry = await entry_for(db_session, ds)
    entry.table_comment = "不公开 secret_phone"
    ds.columns_json = [{**c, "comment": "不能公开 secret_phone"} for c in ds.columns_json]
    ds.description = "包含 secret_phone"
    metrics = [
        Metric(
            dataset_id=ds.id,
            code=code,
            name="任务量",
            description="夹带 secret_phone",
            status="certified",
            expression_sql=expr,
        )
        for code, expr in [
            ("valid_total", "COUNT(*)"),
            ("denied_total", "COUNT(secret_phone)"),
            ("unknown_total", "SUM(missing_field)"),
        ]
    ]
    db_session.add_all(metrics)
    await db_session.flush()
    good = metrics[0]
    result = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="任务量", entity_types=["metric"]),
        tenant_id=ds.tenant_id,
        allowed_domain_ids={ds.domain_id},
        grants=column_grants(catalog["ctx"]),
    )
    assert [h.id for h in result.hits] == [good.id]
    assert "secret_phone" not in result.model_dump_json()
    msgs = build_track2_sql_messages(
        question="任务量",
        dataset=ds,
        dialect="postgres",
        metrics=metrics,
        dimensions=[],
        rules=[],
        golden_sqls=[],
        restricted_columns={"secret_phone", "new_column"},
    )
    assert [m["code"] for m in json.loads(msgs[1]["content"])["metrics_ref"]] == [good.code]
    assert "secret_phone" not in str(msgs) and "missing_field" not in str(msgs)
    calls: list[dict[str, Any]] = []
    cfg = _make_settings(
        embedding_provider="siliconflow",
        embedding_model="Qwen/Qwen3-Embedding-4B",
        embedding_model_version="v1",
        embedding_dim=1024,
        embedding_allow_external=True,
        siliconflow_api_key="sf-fake-1024-key",
    )
    _, provider, _, _ = resolve_embedding_provider(
        cfg, transport=_make_mock_embedding_transport(1024, keyword_basis={}, recorded_calls=calls)
    )
    assert provider
    indexer = SemanticEmbeddingIndexer(session=db_session, provider=provider)
    await indexer.sync(mode="build")
    assert calls and "valid_total" in str(calls)
    for forbidden in ["secret_phone", "missing_field", "denied_total", "unknown_total"]:
        assert forbidden not in str(calls)
    stmt = select(SemanticEmbedding).where(SemanticEmbedding.entity_id.in_([ds.id, good.id]))
    rows = list(await db_session.scalars(stmt))
    assert len(rows) == 2 and all(r.status == "ready" and r.embedding for r in rows)
    calls.clear()
    entry.no_egress = True
    ds.embedding = good.embedding = [1.0, 0.0]
    await db_session.flush()
    docs = await load_embedding_documents(db_session, tenant_id=ds.tenant_id, for_external=True)
    assert {d.entity_id for d in docs if d.no_egress and not d.text} >= {ds.id, good.id}
    # The catalog policy takes effect immediately, even before the next sync.
    blocked = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="任务量", entity_types=["metric"], dataset_id=ds.id),
        tenant_id=ds.tenant_id,
        allowed_domain_ids={ds.domain_id},
        grants=column_grants(catalog["ctx"]),
        embedding_provider=provider,
    )
    assert blocked.degradation_reason == "NO_EGRESS_POLICY" and not calls
    assert blocked.hits and all(
        h.no_egress and not h.metadata["expression_sql"] for h in blocked.hits
    )
    await indexer.sync()
    assert not calls and ds.embedding is None and good.embedding is None
    rows = list(await db_session.scalars(stmt.execution_options(populate_existing=True)))
    assert len(rows) == 2 and all(
        r.status == "blocked_no_egress" and r.embedding is None for r in rows
    )


@pytest.mark.parametrize(
    ("asynchronous", "error", "state"),
    [(False, True, "failed"), (True, True, "failed"), (True, False, "submitted")],
)
async def test_execution_confirmation(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    asynchronous: bool,
    error: bool,
    state: str,
) -> None:
    from datetime import UTC, datetime

    from app.modules.datasources.connectors.base import AsyncJobHandle, ExplainEstimate

    calls = []

    async def explain(*args: Any, **kwargs: Any) -> ExplainEstimate:
        return ExplainEstimate(recommend_async=asynchronous)

    async def run(*args: Any, **kwargs: Any) -> AsyncJobHandle:
        calls.append(True)
        if error:
            raise ConnectionError("unavailable")
        return AsyncJobHandle(
            job_id="queued", datasource_id="source", submitted_at=datetime.now(UTC)
        )

    monkeypatch.setattr(_FakeConnector, "explain_query", explain)
    monkeypatch.setattr(_FakeConnector, "submit_async" if asynchronous else "execute_sync", run)
    _, tr, steps, events = await ask(db_session, test_settings, catalog, "任务数")
    assert calls and not any(e.event == "result" for e in events)
    assert tr.execution_status != "completed"
    assert steps["table_selection"]["modeled_fallback_status"] == state
    assert not steps["table_selection"]["modeled_fallback"]


async def test_metric_key_and_no_catalog_draft_score(
    db_session: AsyncSession, catalog: dict[str, Any]
) -> None:
    from app.modules.nl2sql.table_selector import _usable_evidence

    ds = catalog["entity_task"]
    metrics = [
        Metric(dataset_id=ds.id, code=f"m{i}", name="任务数", status=status, expression_sql=sql)
        for i, (status, sql) in enumerate(
            [
                ("certified", "COUNT(*)"),
                ("certified", "(count( * )) AS total"),
                ("draft", "COUNT(city)"),
            ]
        )
    ]
    db_session.add_all(metrics)
    await db_session.flush()
    hits = [
        SemanticSearchHit(
            entity_type="metric",
            id=m.id,
            dataset_id=ds.id,
            name=m.name,
            score=0.95,
            match_source="mock",
            snippet="",
        )
        for m in metrics
    ]
    assert _usable_evidence("任务数", hits, metrics, {"city"}) == {"COUNT(*)"}
    decision = await select_candidate_table(
        db_session,
        question="任务数",
        hits=hits[-1:],
        open_entity_dataset_ids=set(),
        user_ctx=catalog["ctx"],
        domain_obj=catalog["domain"],
        datasource_id=None,
        allowed_datasource_ids={ds.datasource_id},
        anchored_table=None,
        dataset_ref=None,
        default_dataset_id=None,
    )
    assert decision.candidates and all(c.scores["metric"] == 0 for c in decision.candidates)
    assert not decision.selected_bundle


@pytest.mark.parametrize(("score", "level"), [(0.861, 4), (0.86, 2), (0.85, 2)])
def test_conflict_margin_strict_boundary(score: float, level: int) -> None:
    from app.modules.nl2sql.table_selector import CandidateScoreBreakdown, _arbitrate

    a, b = [
        CandidateScoreBreakdown(uuid.uuid4(), code, code, uuid.uuid4(), uuid.uuid4(), code, 0, {})
        for code in ("core", "asset")
    ]
    rows = {
        a.dataset_id: {
            "covered_terms": ["任务"],
            "coverage_ratio": 1.0,
            "table_role": "entity",
            "name_quality": 1,
            "score": score,
        }
    }
    hit = SemanticSearchHit(
        entity_type="metric",
        id=uuid.uuid4(),
        dataset_id=b.dataset_id,
        name="办结率",
        score=0.96,
        match_source="strong_asset",
        snippet="",
    )
    arb = _arbitrate(
        [a, b],
        rows,
        {a.dataset_id: [], b.dataset_id: [hit]},
        0.10,
        {a.dataset_id: set(), b.dataset_id: set()},
    )
    assert arb and arb.level == level and arb.contenders == ([a, b] if level == 4 else [a])


async def test_complete_physical_inventory_and_legacy_truncation(
    db_session: AsyncSession, catalog: dict[str, Any], test_settings: Settings
) -> None:
    from app.modules.catalog_policy import physical_inventory
    from app.modules.datasources.connectors.base import ColumnMeta, TableMeta
    from app.modules.semantic.catalog import sync_table_catalog
    from app.modules.semantic.embeddings.indexer import load_embedding_documents
    from app.modules.semantic.schemas import TableCatalogEntryResponse

    ds = catalog["entity_task"]
    cols = [
        ColumnMeta(name="city", data_type="text", comment="按 late_secret 处理"),
        *[ColumnMeta(name=f"col{i}", data_type="text") for i in range(120)],
        ColumnMeta(name="late_secret", data_type="text"),
    ]
    connector = _FakeConnector(
        [
            TableMeta(
                schema_name="public",
                table_name=ds.source_table,
                table_type="table",
                comment="任务主表 late_secret",
                columns=cols,
            )
        ]
    )
    report = await sync_table_catalog(
        db_session,
        connector_resolver=lambda _: connector,
        tenant_id=ds.tenant_id,
        datasource_id=ds.datasource_id,
        deactivate_missing=False,
    )
    assert not report.errors
    entry = await entry_for(db_session, ds)
    assert physical_inventory(entry) == ({c.name for c in cols}, True)
    public = TableCatalogEntryResponse.model_validate(entry)
    assert "_physical_columns" not in public.model_dump_json()
    db_session.add(
        BusinessRule(domain_id=ds.domain_id, title="测试", rule_text="依赖 late_secret", priority=1)
    )
    await db_session.flush()
    provider, tr, _, _ = await ask(db_session, test_settings, catalog, "任务数", anchor=str(ds.id))
    assert tr.execution_status == "completed"
    prompt = json.dumps(provider.messages, ensure_ascii=False)
    assert "late_secret" not in prompt and "按登记地市归属" in prompt
    entry.column_comments_json = [{"name": c.name, "comment": "历史自由文本"} for c in cols[:120]]
    entry.table_comment = "旧的任务主表说明"
    ds.description = "旧的任务主表说明"
    await db_session.flush()
    assert not physical_inventory(entry)[1]
    provider, tr, _, _ = await ask(db_session, test_settings, catalog, "任务数", anchor=str(ds.id))
    assert tr.execution_status == "completed"
    docs = await load_embedding_documents(db_session, tenant_id=ds.tenant_id, for_external=True)
    output = json.dumps(provider.messages, ensure_ascii=False) + " ".join(
        d.text for d in docs if d.dataset_id in {ds.id, None}
    )
    for text in ["历史自由文本", "旧的任务主表说明", "所属地市", "按登记地市归属", "late_secret"]:
        assert text not in output


async def test_catalog_resync_preserves_manual_no_egress_across_all_branches(
    db_session: AsyncSession,
) -> None:
    from app.db.models.semantic import SemanticEmbedding
    from app.modules.datasources.connectors.base import ColumnMeta, TableMeta
    from app.modules.semantic.catalog import sync_table_catalog
    from app.modules.semantic.embeddings.indexer import load_embedding_documents

    dom = Domain(code="resync_dom", name="重同步域", no_egress=False)
    src = DataSource(
        name="重同步库",
        engine_type="postgresql",
        credentials_encrypted="unused",
        last_test_status="ok_readonly",
        connection_meta_json={"no_egress": False},
    )
    db_session.add_all([dom, src])
    await db_session.flush()
    virtual_ds = Dataset(
        domain_id=dom.id,
        datasource_id=src.id,
        code="vw_virtual",
        name="虚拟视图数据集",
        source_schema="public",
        source_table="vw_virtual",
        base_sql="SELECT city FROM public.raw_orders",
        description="初始虚拟描述",
        columns_json=[{"name": "city", "type": "text", "comment": "初始地市"}],
        no_egress=False,
    )
    inherited_ds = Dataset(
        domain_id=dom.id,
        datasource_id=src.id,
        code="inherited_tbl",
        name="继承禁出网表",
        source_schema="public",
        source_table="inherited_tbl",
        columns_json=[{"name": "city", "type": "text", "comment": "地市"}],
        no_egress=True,
    )
    db_session.add_all([virtual_ds, inherited_ds])
    await db_session.flush()

    connector = _FakeConnector(
        [
            TableMeta(
                schema_name="public",
                table_name="raw_unmodeled",
                table_type="table",
                comment="初始未建模注释",
                columns=[ColumnMeta(name="col_a", data_type="text", comment="初始列注释")],
            ),
            TableMeta(
                schema_name="public",
                table_name="inherited_tbl",
                table_type="table",
                comment="继承表注释",
                columns=[ColumnMeta(name="city", data_type="text", comment="地市")],
            ),
        ]
    )
    await sync_table_catalog(
        db_session,
        connector_resolver=lambda _: connector,
        tenant_id=dom.tenant_id,
        datasource_id=src.id,
    )
    entries = {
        e.table_name: e
        for e in await db_session.scalars(
            select(TableCatalogEntry).where(TableCatalogEntry.datasource_id == src.id)
        )
    }
    raw_entry = entries["raw_unmodeled"]
    vw_entry = entries["vw_virtual"]
    inh_entry = entries["inherited_tbl"]
    assert not raw_entry.no_egress and not vw_entry.no_egress and inh_entry.no_egress

    # Manually flip no_egress=True on unmodeled physical table and base_sql virtual dataset.
    raw_entry.no_egress = True
    vw_entry.no_egress = True
    # Seed fake ready embeddings to ensure resync clears them when manual no_egress is detected.
    for ent in (raw_entry, vw_entry):
        db_session.add(
            SemanticEmbedding(
                tenant_id=dom.tenant_id,
                entity_type="table_catalog",
                entity_id=ent.id,
                domain_id=dom.id,
                dataset_id=ent.dataset_id,
                provider="local",
                model_name="m",
                model_version="v1",
                dimension=2,
                content_hash="h",
                status="ready",
                embedding=[0.1, 0.2],
            )
        )
    await db_session.flush()

    # Mutate metadata on all three entries and lift the inherited flag on inherited_ds.
    connector._tables = [
        TableMeta(
            schema_name="public",
            table_name="raw_unmodeled",
            table_type="table",
            comment="更新后未建模机密注释",
            columns=[ColumnMeta(name="col_a", data_type="text", comment="更新后列注释")],
        ),
        TableMeta(
            schema_name="public",
            table_name="inherited_tbl",
            table_type="table",
            comment="已解除继承注释",
            columns=[ColumnMeta(name="city", data_type="text", comment="地市")],
        ),
    ]
    virtual_ds.description = "更新后虚拟视图敏感描述"
    virtual_ds.columns_json = [{"name": "city", "type": "text", "comment": "更新后地市"}]
    inherited_ds.no_egress = False
    await db_session.flush()

    await sync_table_catalog(
        db_session,
        connector_resolver=lambda _: connector,
        tenant_id=dom.tenant_id,
        datasource_id=src.id,
    )
    await db_session.refresh(raw_entry)
    await db_session.refresh(vw_entry)
    await db_session.refresh(inh_entry)

    # Manual no_egress MUST stay True and scrub comments on both unmodeled and base_sql entries.
    assert raw_entry.no_egress is True
    assert raw_entry.table_comment == "" and "机密注释" not in raw_entry.display_name
    assert vw_entry.no_egress is True
    assert vw_entry.table_comment == ""
    # Inherited-only entry lifts cleanly once upstream flag is disabled.
    assert inh_entry.no_egress is False
    assert inh_entry.table_comment == "已解除继承注释"

    # Seeded vectors for manual no_egress entries MUST be invalidated/cleared.
    embs = list(
        await db_session.scalars(
            select(SemanticEmbedding).where(
                SemanticEmbedding.entity_id.in_([raw_entry.id, vw_entry.id])
            )
        )
    )
    assert len(embs) == 2 and all(e.status == "invalidated" and e.embedding is None for e in embs)

    # External embedding document loader MUST block both manual no_egress entries.
    docs = await load_embedding_documents(db_session, tenant_id=dom.tenant_id, for_external=True)
    doc_by_id = {d.entity_id: d for d in docs}
    assert doc_by_id[raw_entry.id].skip_reason == "no_egress_policy"
    assert doc_by_id[vw_entry.id].skip_reason == "no_egress_policy"

    # Resync a third time with a legacy row lacking provenance markers -> fail-closed preserved.
    raw_entry.column_comments_json = []
    vw_entry.column_comments_json = []
    await db_session.flush()
    await sync_table_catalog(
        db_session,
        connector_resolver=lambda _: connector,
        tenant_id=dom.tenant_id,
        datasource_id=src.id,
    )
    await db_session.refresh(raw_entry)
    await db_session.refresh(vw_entry)
    assert raw_entry.no_egress is True and vw_entry.no_egress is True


async def test_expression_alias_sanitization_semantic_router_and_prompt_guards(
    client: AsyncClient,
    db_session: AsyncSession,
    catalog: dict[str, Any],
    seeded_users: dict[str, Any],
) -> None:
    from app.modules.catalog_policy import metric_key
    from app.modules.nl2sql.prompts import build_track1_spec_messages, build_track2_sql_messages
    from tests.test_semantic import _login

    ds = catalog["entity_task"]
    ds.default_time_column = "secret_phone"
    ds.description = "说明中包含 secret_phone"
    entry = await entry_for(db_session, ds)
    entry.table_comment = "跨列注释提及 secret_phone 情报"
    entry.business_description = "包含 secret_phone 的台账"
    entry.column_comments_json = [
        {"name": "", "_physical_columns": ["city", "secret_phone", "new_column"]},
        {"name": "city", "comment": "关联 secret_phone 线索"},
    ]

    bad_alias_metric = Metric(
        dataset_id=ds.id,
        code="alias_leak",
        name="任务口径",
        status="certified",
        expression_sql='COUNT(*) AS "secret_phone"',
    )
    bad_comment_metric = Metric(
        dataset_id=ds.id,
        code="comment_leak",
        name="任务口径二",
        status="certified",
        expression_sql="(COUNT(*)) /* secret_phone */",
    )
    good_alias_metric = Metric(
        dataset_id=ds.id,
        code="clean_total",
        name="合法任务量",
        status="certified",
        expression_sql="(COUNT(city)) AS raw_total_alias",
        synonyms_json=["合法同义词", "包含secret_phone同义词"],
    )
    sens_dim = Dimension(
        dataset_id=ds.id,
        code="city_dim",
        name="地市维度",
        column_expr="city",
        description="按 secret_phone 划分",
        synonyms_json=["区域", "映射secret_phone"],
    )
    sensitive_base_dim = Dimension(
        dataset_id=ds.id,
        code="secret_phone_dim",
        name="敏感电话维度",
        column_expr="secret_phone",
        description="敏感电话信息情报",
        is_sensitive=True,
    )
    bad_rule = BusinessRule(
        domain_id=ds.domain_id,
        dataset_id=ds.id,
        code="rule_bad",
        title="规则",
        rule_text="过滤 secret_phone 字段",
        sql_expr="secret_phone IS NOT NULL",
    )
    bad_golden = GoldenSQL(
        dataset_id=ds.id,
        code="golden_bad",
        question="任务查询泄露",
        sql_text="SELECT secret_phone FROM public.entity_task",
        is_verified=True,
        status="verified",
    )
    good_golden = GoldenSQL(
        dataset_id=ds.id,
        code="golden_good",
        question="合法任务查询",
        sql_text="SELECT city FROM public.entity_task",
        is_verified=True,
        status="verified",
    )
    db_session.add_all(
        [
            bad_alias_metric,
            bad_comment_metric,
            good_alias_metric,
            sens_dim,
            sensitive_base_dim,
            bad_rule,
            bad_golden,
            good_golden,
        ]
    )
    await db_session.commit()

    # metric_key intercepts denied identifiers in Alias and outer comments, emits canonical SQL.
    assert (
        metric_key(bad_alias_metric, {"city"}, denied={"secret_phone"}, dialect="postgres") is None
    )
    assert (
        metric_key(bad_comment_metric, {"city"}, denied={"secret_phone"}, dialect="postgres")
        is None
    )
    assert (
        metric_key(good_alias_metric, {"city"}, denied={"secret_phone"}, dialect="postgres")
        == "COUNT(city)"
    )

    # semantic/router POST /api/v1/semantic/search sanitizes ALL 6 entity types.
    tok = await _login(client, "admin", str(seeded_users["admin"]["password"]))
    resp = await client.post(
        "/api/v1/semantic/search",
        headers={"Authorization": f"Bearer {tok}"},
        json={
            "query": "任务",
            "domain_id": str(ds.domain_id),
            "entity_types": [
                "dataset",
                "metric",
                "dimension",
                "business_rule",
                "golden_sql",
                "table_catalog",
            ],
            "top_k": 50,
        },
    )
    assert resp.status_code == 200
    body_text = resp.text
    assert "secret_phone" not in body_text
    assert "raw_total_alias" not in body_text
    hits = resp.json()["hits"]
    metric_hits = {h["code"]: h for h in hits if h["entity_type"] == "metric"}
    assert "alias_leak" not in metric_hits and "comment_leak" not in metric_hits
    assert metric_hits["clean_total"]["metadata"]["expression_sql"] == "COUNT(city)"
    golden_codes = {h["code"] for h in hits if h["entity_type"] == "golden_sql"}
    assert "golden_bad" not in golden_codes and "golden_good" in golden_codes
    rule_codes = {h["code"] for h in hits if h["entity_type"] == "business_rule"}
    assert "rule_bad" not in rule_codes
    ds_hit = next(h for h in hits if h["entity_type"] == "dataset" and h["code"] == ds.code)
    assert ds_hit["metadata"]["default_time_column"] is None

    # table_catalog_retrieval entity coverage MUST NOT be polluted by cross-column comment.
    st1 = await run_stage1_catalog_retrieval(
        db_session,
        question="今年情报数",
        tenant_id=ds.tenant_id,
        domain_obj=catalog["domain"],
        allowed_domain_ids={ds.domain_id},
        datasource_id=None,
        allowed_datasource_ids={ds.datasource_id},
        grants={ds.id: {"city"}},
    )
    task_row = next((c for c in st1.candidates if c.get("dataset_id") == str(ds.id)), None)
    assert task_row is not None
    assert "情报" not in task_row["covered_terms"]
    assert "情报" in task_row["missing_terms"]
    assert task_row["coverage_ratio"] == 0.0
    assert any(g.get("dataset_id") == str(ds.id) for g in st1.gated_out_modeled)

    # prompts.py NEVER emits restricted default_time_column, restricted synonyms, or raw alias SQL.
    t1_msgs = build_track1_spec_messages(
        question="合法任务量",
        dataset=ds,
        metrics=[bad_alias_metric, good_alias_metric],
        dimensions=[sens_dim],
        rules=[bad_rule],
        golden_sqls=[bad_golden, good_golden],
        restricted_columns={"secret_phone", "new_column"},
        dialect="postgres",
    )
    t1_payload = json.loads(t1_msgs[1]["content"])
    assert t1_payload["dataset"]["default_time_column"] is None
    assert "secret_phone" not in t1_msgs[1]["content"]
    assert t1_payload["metrics"][0]["synonyms"] == ["合法同义词"]
    assert t1_payload["dimensions"][0]["synonyms"] == ["区域"]

    t2_msgs = build_track2_sql_messages(
        question="合法任务量",
        table_comment=entry.table_comment,
        dataset=ds,
        dialect="postgres",
        metrics=[bad_alias_metric, good_alias_metric],
        dimensions=[sens_dim],
        rules=[bad_rule],
        golden_sqls=[bad_golden, good_golden],
        restricted_columns={"secret_phone", "new_column"},
    )
    t2_payload = json.loads(t2_msgs[1]["content"])
    assert "secret_phone" not in t2_msgs[1]["content"]
    assert "raw_total_alias" not in t2_msgs[1]["content"]
    assert t2_payload["metrics_ref"] == [
        {"code": "clean_total", "name": "合法任务量", "expression": "COUNT(city)"}
    ]


async def test_real_retrieval_reaches_both_sides_of_conflict_margin(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
) -> None:
    """Reach both sides of the 0.10 conflict margin through real Stage-1 + bypass retrieval."""
    case = catalog["entity_case"]
    task = catalog["entity_task"]
    # Near-match verified GoldenSQL has residual_terms=[] and whole_question=False,
    # so real retrieval reaches the exact abs(stage1_score - strong_score) < margin gate.
    db_session.add(
        GoldenSQL(
            dataset_id=case.id,
            code="gs_near_margin",
            question="今年任务总量",
            sql_text="SELECT COUNT(*) FROM public.entity_case",
            is_verified=True,
            status="verified",
        )
    )
    await db_session.flush()
    cfg = test_settings.model_copy(update={"table_arbitration_conflict_margin": 0.10})
    task_entry = await entry_for(db_session, task)

    # Side 1: tight entity name match -> abs(stage1_score - 0.98) < 0.10 -> Level 4 clarification.
    task_entry.display_name = "任务主表"
    task_entry.table_comment = "任务主表"
    await db_session.flush()
    _, tr_tie, steps_tie, events_tie = await ask(db_session, cfg, catalog, "今年任务总量呢")
    assert tr_tie.execution_status == "clarification_required"
    assert steps_tie["table_selection"]["arbitration_level"] == 4
    assert steps_tie["table_selection"]["arbitration_rule"] == "entity_asset_conflict"
    assert any(e.event == "clarification" for e in events_tie)
    tie_stage1 = next(
        c
        for c in steps_tie["retrieve"]["two_stage_retrieval"]["stage1_candidates"]
        if c["dataset_id"] == str(task.id)
    )
    tie_strong = steps_tie["retrieve"]["two_stage_retrieval"]["strong_bypass"][0]["score"]
    assert abs(tie_stage1["score"] - tie_strong) < 0.10

    # Side 2: diluted display name -> abs(stage1_score - 0.98) >= 0.10 -> Level 2/3 win.
    task_entry.display_name = "任务信息记录表"
    task_entry.table_comment = "任务信息记录表"
    task.name = "任务信息记录表"
    await db_session.flush()
    _, tr_win, steps_win, events_win = await ask(db_session, cfg, catalog, "今年任务总量呢")
    assert tr_win.execution_status == "completed"
    assert tr_win.dataset_id == task.id
    assert steps_win["table_selection"]["arbitration_level"] in {2, 3}
    assert not any(e.event == "clarification" for e in events_win)
    win_stage1 = next(
        c
        for c in steps_win["retrieve"]["two_stage_retrieval"]["stage1_candidates"]
        if c["dataset_id"] == str(task.id)
    )
    win_strong = steps_win["retrieve"]["two_stage_retrieval"]["strong_bypass"][0]["score"]
    assert abs(win_stage1["score"] - win_strong) >= 0.10


async def test_secondary_entity_check_excludes_sensitive_dim_comment_and_pg_trgm_uses_safe_texts(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sensitive dimension base-column comments never confer coverage in Stage-1 or Stage-2."""
    from app.modules.semantic import retrieval as sem_retrieval
    from app.modules.semantic.schemas import SemanticSearchRequest
    from sqlalchemy.dialects import postgresql

    case = catalog["entity_case"]
    case.columns_json = [
        *case.columns_json,
        {"name": "intel_note", "type": "text", "comment": "情报关联备注"},
    ]
    # Grant intel_note in the caller scope so ONLY the sensitive dimension rule blocks it.
    catalog["ctx"].scopes[case.id]["columns"]["intel_note"] = "allow"
    case_entry = await entry_for(db_session, case)
    case_entry.column_comments_json = [
        {
            "name": "",
            "_physical_columns": ["city", "secret_phone", "new_column", "intel_note"],
        },
        {"name": "city", "comment": "所属地市"},
        {"name": "intel_note", "comment": "情报线索来源"},
    ]
    db_session.add_all(
        [
            Dimension(
                dataset_id=case.id,
                code="intel_note_dim",
                name="内部敏感维度",
                column_expr="intel_note",
                description="机密情报维度",
                is_sensitive=True,
            ),
            Metric(
                dataset_id=case.id,
                code="case_close_rate",
                name="办结率",
                status="certified",
                expression_sql="COUNT(city)",
            ),
        ]
    )
    await db_session.flush()

    # Full orchestrator flow: "情报的办结率" matches certified metric "办结率" on case
    # with residual_terms=["情报"]. It MUST NOT pass secondary entity coverage via intel_note.
    _, tr, steps, events = await ask(db_session, test_settings, catalog, "情报的办结率")
    assert tr.execution_status == "clarification_required"
    assert steps["table_selection"]["arbitration_level"] == 4
    assert steps["table_selection"]["arbitration_rule"] == "entity_asset_conflict"
    assert any(e.event == "clarification" for e in events)

    # Also verify direct select_candidate_table without Stage-1 corpora still excludes it.
    bypass = await recall_strong_assets(
        db_session,
        question="情报的办结率",
        user_ctx=catalog["ctx"],
        domain=catalog["domain"],
        allowed_datasource_ids={catalog["source"].id},
    )
    assert any(h.entity_type == "metric" and h.code == "case_close_rate" for h in bypass)
    direct_sel = await select_candidate_table(
        db_session,
        question="情报的办结率",
        hits=bypass,
        open_entity_dataset_ids=set(),
        user_ctx=catalog["ctx"],
        domain_obj=catalog["domain"],
        datasource_id=None,
        allowed_datasource_ids={catalog["source"].id},
        anchored_table=None,
        dataset_ref=None,
        default_dataset_id=None,
        catalog_entries_by_ds_id={case.id: case_entry},
    )
    assert direct_sel.selected_bundle is None
    assert direct_sel.arbitration is not None
    assert direct_sel.arbitration.level == 4
    assert direct_sel.arbitration.rule == "entity_asset_conflict"

    # Verify semantic/retrieval.py pg_trgm path scores ONLY filtered name/description.
    case.name = "案件汇总表"
    case.description = "内部说明包含 secret_phone 机密词"
    await db_session.flush()

    captured_pg_sql: list[tuple[str, dict[str, Any]]] = []
    real_execute = db_session.execute

    async def _capturing_execute(stmt: Any, *args: Any, **kwargs: Any) -> Any:
        sql_str = str(stmt)
        if "similarity" in sql_str.lower():
            compiled = stmt.compile(dialect=postgresql.dialect())
            captured_pg_sql.append((str(compiled), dict(compiled.params or {})))

            class _FakeResult:
                def all(self) -> list[tuple[str, float]]:
                    return [(str(case.id), 0.72)]

            return _FakeResult()
        return await real_execute(stmt, *args, **kwargs)

    async def _fake_pg_caps(_session: Any) -> tuple[bool, bool, bool]:
        return (True, True, False)

    monkeypatch.setattr(sem_retrieval, "_detect_pg_capabilities", _fake_pg_caps)
    monkeypatch.setattr(db_session, "execute", _capturing_execute)
    resp = await sem_retrieval.hybrid_search(
        db_session,
        SemanticSearchRequest(
            query="secret_phone",
            domain_id=case.domain_id,
            entity_types=["dataset"],
            top_k=10,
        ),
        allowed_domain_ids={case.domain_id},
        tenant_id=case.tenant_id,
        allowed_datasource_ids={case.datasource_id},
        grants={case.id: {"city"}},
    )
    assert len(captured_pg_sql) == 1
    pg_sql, pg_params = captured_pg_sql[0]
    assert "filtered_ds_texts" in pg_sql
    assert "datasets" not in pg_sql.lower()
    assert "secret_phone" not in " ".join(
        str(v) for k, v in pg_params.items() if "similarity" not in k
    )
    assert "机密词" not in " ".join(str(v) for v in pg_params.values())
    assert resp.channels[1].engine == "pg_trgm"


async def test_metric_alias_and_dialect_guards_across_indexer_strong_assets_selector_orchestrator(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
) -> None:
    """Denied aliases and dialect-quoted identifiers are checked across all 4 call sites."""
    from app.modules.semantic.embeddings.indexer import load_embedding_documents
    from app.modules.semantic.embeddings.texts import build_metric_document

    ds = catalog["entity_task"]
    src = catalog["source"]
    src.engine_type = "mysql"
    # Clean metric with raw alias -> only canonical expression may enter index document.
    clean_alias_m = Metric(
        dataset_id=ds.id,
        code="clean_alias_metric",
        name="规范任务指标",
        status="certified",
        expression_sql="COUNT(`city`) AS raw_total_alias",
    )
    # Denied column disguised as alias -> blocked in indexer, strong_assets, selector, orchestrator.
    denied_alias_m = Metric(
        dataset_id=ds.id,
        code="denied_alias_metric",
        name="禁列别名指标",
        status="certified",
        expression_sql="COUNT(city) AS `secret_phone`",
    )
    db_session.add_all([clean_alias_m, denied_alias_m])
    await db_session.flush()

    # 1. texts.py + indexer.py (load_embedding_documents passes denied set and MySQL dialect)
    direct_doc = build_metric_document(
        clean_alias_m,
        ds=ds,
        domain=catalog["domain"],
        restricted_cols={"secret_phone", "new_column"},
        dialect="mysql",
    )
    assert direct_doc.skip_reason is None
    assert "raw_total_alias" not in direct_doc.text
    assert "COUNT(`city`)" in direct_doc.text

    docs = await load_embedding_documents(db_session, tenant_id=ds.tenant_id, for_external=False)
    doc_by_id = {d.entity_id: d for d in docs if d.entity_type == "metric"}
    assert doc_by_id[clean_alias_m.id].skip_reason is None
    assert "raw_total_alias" not in doc_by_id[clean_alias_m.id].text
    assert "COUNT(`city`)" in doc_by_id[clean_alias_m.id].text
    assert doc_by_id[denied_alias_m.id].skip_reason == "restricted_dependency"
    assert doc_by_id[denied_alias_m.id].text == ""

    # 2. strong_assets.py blocks denied alias metric and allows clean canonical metric
    strong_hits = await recall_strong_assets(
        db_session,
        question="禁列别名指标",
        user_ctx=catalog["ctx"],
        domain=catalog["domain"],
        allowed_datasource_ids={src.id},
    )
    assert not any(h.id == denied_alias_m.id for h in strong_hits)
    strong_clean = await recall_strong_assets(
        db_session,
        question="规范任务指标",
        user_ctx=catalog["ctx"],
        domain=catalog["domain"],
        allowed_datasource_ids={src.id},
    )
    assert any(h.id == clean_alias_m.id for h in strong_clean)

    # 3. table_selector.py rejects denied alias metric from usable evidence / Level 1 arbitration
    fake_denied_hit = SemanticSearchHit(
        entity_type="metric",
        id=denied_alias_m.id,
        dataset_id=ds.id,
        domain_id=ds.domain_id,
        code=denied_alias_m.code,
        name=denied_alias_m.name,
        score=0.99,
        match_source="strong_asset",
        snippet="",
        metadata={"matched_label": denied_alias_m.name, "residual_terms": []},
    )
    sel = await select_candidate_table(
        db_session,
        question="禁列别名指标",
        hits=[fake_denied_hit],
        open_entity_dataset_ids=set(),
        user_ctx=catalog["ctx"],
        domain_obj=catalog["domain"],
        datasource_id=None,
        allowed_datasource_ids={src.id},
        anchored_table=None,
        dataset_ref=None,
        default_dataset_id=None,
    )
    assert sel.selected_bundle is None

    # 4. orchestrator.py rejects explicit selected_metric_id with denied alias under MySQL dialect
    provider = Recorder("SELECT city, COUNT(*) AS n FROM entity_task GROUP BY city")
    gateway = LLMGateway(settings=test_settings, session=db_session, provider=provider)
    orch = NL2SQLOrchestrator(
        session=db_session,
        llm_gateway=gateway,
        llm_configured=True,
        connector_resolver=lambda _: _FakeConnector([]),
        settings=test_settings,
        sql_model="stub-model",
    )
    events = [
        ev
        async for ev in orch.stream_ask(
            question="禁列别名指标",
            user_ctx=catalog["ctx"],
            domain_id=ds.domain_id,
            selected_metric_id=denied_alias_m.id,
        )
    ]
    err_ev = next((e for e in events if e.event == "error"), None)
    assert err_ev is not None and err_ev.code == "METRIC_UNAVAILABLE"
    assert not any(e.event == "result" for e in events)


async def test_tightened_filter_clears_stale_and_legacy_vectors_on_failed_or_aborted_rebuild(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
) -> None:
    """When filter tightening changes content_hash, old vectors are cleared before rebuild."""
    from app.db.models.semantic import SemanticEmbedding
    from app.modules.semantic.embeddings.config import EmbeddingProfile
    from app.modules.semantic.embeddings.indexer import SemanticEmbeddingIndexer
    from app.modules.semantic.embeddings.provider import EmbeddingProviderError
    from app.modules.semantic.retrieval import hybrid_search
    from app.modules.semantic.schemas import SemanticSearchRequest

    class _StubEmbProvider:
        def __init__(self, fail_mode: str | None = None) -> None:
            self.fail_mode = fail_mode
            self.profile = EmbeddingProfile(
                provider="local_openai_compatible",
                endpoint_url="http://127.0.0.1:11434/v1/embeddings",
                model_name="stub-emb",
                model_version="v1",
                dimension=3,
                send_dimensions_param=False,
                allow_external=False,
                is_external_endpoint=False,
                timeout_seconds=5.0,
                batch_size=16,
                max_retries=0,
                api_key_source="none",
            )

        async def embed_texts(
            self, texts: list[str], *, content_kind: str, no_egress: bool = False
        ) -> list[list[float]]:
            if self.fail_mode == "provider_error":
                raise EmbeddingProviderError("simulated failure", code="EMBEDDING_AUTH_ERROR")
            if self.fail_mode == "crash":
                raise RuntimeError("simulated mid-flight abort")
            return [[0.8, 0.5, 0.1] for _ in texts]

    ds = catalog["entity_task"]
    ds.columns_json = [
        {"name": "city", "type": "text", "comment": "所属地市"},
        {"name": "region_note", "type": "text", "comment": "区域补充说明"},
        {"name": "secret_phone", "type": "text", "comment": "保密字段"},
    ]
    ds.description = "任务描述"
    ds.embedding = [0.8, 0.5, 0.1]
    task_entry = await entry_for(db_session, ds)
    task_entry.column_comments_json = [
        {
            "name": "",
            "_physical_columns": ["city", "region_note", "secret_phone"],
        },
        {"name": "city", "comment": "所属地市"},
        {"name": "region_note", "comment": "区域补充说明"},
    ]
    await db_session.commit()

    # Step 1: initial build populates ready SemanticEmbedding row + legacy vector.
    ok_provider = _StubEmbProvider(fail_mode=None)
    indexer_ok = SemanticEmbeddingIndexer(session=db_session, provider=ok_provider)  # type: ignore[arg-type]
    rep1 = await indexer_ok.sync(mode="build", tenant_id=ds.tenant_id, domain_id=ds.domain_id)
    assert rep1.embedded_count > 0
    ds_emb_before = await db_session.scalar(
        select(SemanticEmbedding).where(
            SemanticEmbedding.entity_type == "dataset",
            SemanticEmbedding.entity_id == ds.id,
        )
    )
    assert ds_emb_before is not None and ds_emb_before.status == "ready"
    assert ds_emb_before.embedding is not None
    old_hash = ds_emb_before.content_hash

    # Step 2: tighten filtering by adding a sensitive dimension on city (previously allowed).
    # The dataset document remains rebuildable (skip_reason=None), but its content_hash changes.
    db_session.add(
        Dimension(
            dataset_id=ds.id,
            code="city_sens",
            name="敏感地市维度",
            column_expr="city",
            description="敏感地市",
            is_sensitive=True,
        )
    )
    await db_session.commit()
    from app.modules.semantic.embeddings.indexer import load_embedding_documents

    rechecked_docs = await load_embedding_documents(
        db_session, tenant_id=ds.tenant_id, domain_id=ds.domain_id, for_external=False
    )
    ds_doc_after = next(
        d for d in rechecked_docs if d.entity_type == "dataset" and d.entity_id == ds.id
    )
    assert ds_doc_after.skip_reason is None
    assert ds_doc_after.content_hash != old_hash

    # Step 3a: rebuild aborts mid-flight with unexpected RuntimeError -> stale vector MUST be gone.
    crash_indexer = SemanticEmbeddingIndexer(
        session=db_session,
        provider=_StubEmbProvider(fail_mode="crash"),  # type: ignore[arg-type]
    )
    with pytest.raises(RuntimeError, match="simulated mid-flight abort"):
        await crash_indexer.sync(mode="incremental", tenant_id=ds.tenant_id, domain_id=ds.domain_id)
    await db_session.refresh(ds_emb_before)
    await db_session.refresh(ds)
    assert ds_emb_before.content_hash == old_hash
    assert ds_emb_before.status == "stale"
    assert ds_emb_before.embedding is None
    assert ds.embedding is None

    # Retrieval MUST NOT read the cleared vector via profile path OR legacy query_embedding path.
    resp_profile = await hybrid_search(
        db_session,
        SemanticSearchRequest(
            query="任务",
            domain_id=ds.domain_id,
            dataset_id=ds.id,
            entity_types=["dataset"],
            top_k=10,
        ),
        allowed_domain_ids={ds.domain_id},
        tenant_id=ds.tenant_id,
        allowed_datasource_ids={ds.datasource_id},
        embedding_provider=ok_provider,  # type: ignore[arg-type]
    )
    assert resp_profile.vector_status != "used"
    assert not any(
        h.entity_type == "dataset"
        and h.id == ds.id
        and h.metadata.get("channel_scores", {}).get("vector", 0.0) > 0
        for h in resp_profile.hits
    )

    resp_legacy = await hybrid_search(
        db_session,
        SemanticSearchRequest(
            query="任务",
            domain_id=ds.domain_id,
            dataset_id=ds.id,
            entity_types=["dataset"],
            top_k=10,
            query_embedding=[0.8, 0.5, 0.1],
        ),
        allowed_domain_ids={ds.domain_id},
        tenant_id=ds.tenant_id,
        allowed_datasource_ids={ds.datasource_id},
        settings=test_settings,
    )
    assert not any(
        h.entity_type == "dataset"
        and h.id == ds.id
        and h.metadata.get("channel_scores", {}).get("vector", 0.0) > 0
        for h in resp_legacy.hits
    )

    # Step 3b: restore ready vector with old_hash & legacy embedding; fail with provider error.
    ds_emb_before.status = "ready"
    ds_emb_before.embedding = [0.8, 0.5, 0.1]
    ds.embedding = [0.8, 0.5, 0.1]
    await db_session.commit()
    err_indexer = SemanticEmbeddingIndexer(
        session=db_session,
        provider=_StubEmbProvider(fail_mode="provider_error"),  # type: ignore[arg-type]
    )
    rep_err = await err_indexer.sync(
        mode="incremental", tenant_id=ds.tenant_id, domain_id=ds.domain_id
    )
    assert rep_err.failed_count > 0
    await db_session.refresh(ds_emb_before)
    await db_session.refresh(ds)
    assert ds_emb_before.status == "failed"
    assert ds_emb_before.embedding is None
    assert ds.embedding is None


async def test_cross_profile_rebuild_failure_invalidates_old_profile_and_clears_legacy_vectors(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
) -> None:
    """Switching profile A -> B with no B history invalidates A and clears legacy cols first."""
    from app.db.models.semantic import SemanticEmbedding
    from app.modules.semantic.embeddings.config import EmbeddingProfile
    from app.modules.semantic.embeddings.indexer import (
        SemanticEmbeddingIndexer,
        load_embedding_documents,
    )
    from app.modules.semantic.embeddings.provider import EmbeddingProviderError
    from app.modules.semantic.retrieval import hybrid_search
    from app.modules.semantic.schemas import SemanticSearchRequest

    class _NamedStubEmbProvider:
        def __init__(self, model_name: str, dim: int, fail_mode: str | None = None) -> None:
            self.fail_mode = fail_mode
            self.profile = EmbeddingProfile(
                provider="local_openai_compatible",
                endpoint_url="http://127.0.0.1:11434/v1/embeddings",
                model_name=model_name,
                model_version="v1",
                dimension=dim,
                send_dimensions_param=False,
                allow_external=False,
                is_external_endpoint=False,
                timeout_seconds=5.0,
                batch_size=16,
                max_retries=0,
                api_key_source="none",
            )

        async def embed_texts(
            self, texts: list[str], *, content_kind: str, no_egress: bool = False
        ) -> list[list[float]]:
            if self.fail_mode == "provider_error":
                raise EmbeddingProviderError("simulated failure", code="EMBEDDING_AUTH_ERROR")
            if self.fail_mode == "crash":
                raise RuntimeError("simulated profile-b abort")
            vec = [0.8, 0.5, 0.1] + [0.0] * max(0, self.profile.dimension - 3)
            return [vec[: self.profile.dimension] for _ in texts]

    ds = catalog["entity_task"]
    ds.embedding = [0.8, 0.5, 0.1]
    metric = Metric(
        dataset_id=ds.id,
        code="cross_prof_metric",
        name="跨配置任务指标",
        status="certified",
        expression_sql="COUNT(city)",
        embedding=[0.8, 0.5, 0.1],
    )
    golden = GoldenSQL(
        dataset_id=ds.id,
        code="cross_prof_golden",
        question="跨配置任务查询",
        sql_text="SELECT city FROM public.entity_task",
        is_verified=True,
        status="verified",
        embedding=[0.8, 0.5, 0.1],
    )
    db_session.add_all([metric, golden])
    await db_session.commit()

    # Profile A builds ready embeddings alongside all three legacy embedding columns.
    prof_a = _NamedStubEmbProvider("profile-a", 3)
    rep_a = await SemanticEmbeddingIndexer(
        session=db_session,
        provider=prof_a,  # type: ignore[arg-type]
    ).sync(mode="build", tenant_id=ds.tenant_id, domain_id=ds.domain_id)
    assert rep_a.embedded_count > 0

    emb_a_ds = await db_session.scalar(
        select(SemanticEmbedding).where(
            SemanticEmbedding.entity_type == "dataset",
            SemanticEmbedding.entity_id == ds.id,
            SemanticEmbedding.model_name == "profile-a",
        )
    )
    emb_a_m = await db_session.scalar(
        select(SemanticEmbedding).where(
            SemanticEmbedding.entity_type == "metric",
            SemanticEmbedding.entity_id == metric.id,
            SemanticEmbedding.model_name == "profile-a",
        )
    )
    assert emb_a_ds is not None and emb_a_ds.status == "ready"
    assert emb_a_m is not None and emb_a_m.status == "ready"

    # Tighten filtering by marking city sensitive (ds remains rebuildable with new content_hash).
    db_session.add(
        Dimension(
            dataset_id=ds.id,
            code="city_sens_cross",
            name="跨配置敏感地市维度",
            column_expr="city",
            description="敏感地市",
            is_sensitive=True,
        )
    )
    await db_session.commit()
    docs_after = await load_embedding_documents(
        db_session, tenant_id=ds.tenant_id, domain_id=ds.domain_id, for_external=False
    )
    ds_doc = next(d for d in docs_after if d.entity_type == "dataset" and d.entity_id == ds.id)
    assert ds_doc.skip_reason is None and ds_doc.content_hash != emb_a_ds.content_hash

    # Profile B has NO history and aborts mid-flight -> Profile A invalidated & legacy cols wiped.
    prof_b_crash = _NamedStubEmbProvider("profile-b", 4, fail_mode="crash")
    with pytest.raises(RuntimeError, match="simulated profile-b abort"):
        await SemanticEmbeddingIndexer(
            session=db_session,
            provider=prof_b_crash,  # type: ignore[arg-type]
        ).sync(mode="incremental", tenant_id=ds.tenant_id, domain_id=ds.domain_id)

    await db_session.refresh(emb_a_ds)
    await db_session.refresh(emb_a_m)
    await db_session.refresh(ds)
    await db_session.refresh(metric)
    await db_session.refresh(golden)
    assert emb_a_ds.status == "stale" and emb_a_ds.embedding is None
    assert emb_a_m.status == "invalidated" and emb_a_m.embedding is None
    assert ds.embedding is None and metric.embedding is None and golden.embedding is None

    # Searching under Profile A or explicit legacy query_embedding cannot read stale vectors.
    resp_a = await hybrid_search(
        db_session,
        SemanticSearchRequest(
            query="任务",
            domain_id=ds.domain_id,
            dataset_id=ds.id,
            entity_types=["dataset"],
            top_k=10,
        ),
        allowed_domain_ids={ds.domain_id},
        tenant_id=ds.tenant_id,
        allowed_datasource_ids={ds.datasource_id},
        embedding_provider=prof_a,  # type: ignore[arg-type]
    )
    assert resp_a.vector_status != "used"
    assert not any(
        h.entity_type == "dataset"
        and h.id == ds.id
        and h.metadata.get("channel_scores", {}).get("vector", 0.0) > 0
        for h in resp_a.hits
    )

    resp_legacy = await hybrid_search(
        db_session,
        SemanticSearchRequest(
            query="任务",
            domain_id=ds.domain_id,
            dataset_id=ds.id,
            entity_types=["dataset"],
            top_k=10,
            query_embedding=[0.8, 0.5, 0.1],
        ),
        allowed_domain_ids={ds.domain_id},
        tenant_id=ds.tenant_id,
        allowed_datasource_ids={ds.datasource_id},
        settings=test_settings,
    )
    assert not any(
        h.entity_type == "dataset"
        and h.id == ds.id
        and h.metadata.get("channel_scores", {}).get("vector", 0.0) > 0
        for h in resp_legacy.hits
    )

    # Restore Profile A ready vector & legacy col, then fail Profile B with EmbeddingProviderError.
    emb_a_ds.status = "ready"
    emb_a_ds.embedding = [0.8, 0.5, 0.1]
    ds.embedding = [0.8, 0.5, 0.1]
    await db_session.commit()
    prof_b_err = _NamedStubEmbProvider("profile-b", 4, fail_mode="provider_error")
    rep_b_err = await SemanticEmbeddingIndexer(
        session=db_session,
        provider=prof_b_err,  # type: ignore[arg-type]
    ).sync(mode="incremental", tenant_id=ds.tenant_id, domain_id=ds.domain_id)
    assert rep_b_err.failed_count > 0
    await db_session.refresh(emb_a_ds)
    await db_session.refresh(ds)
    assert emb_a_ds.status == "stale" and emb_a_ds.embedding is None
    assert ds.embedding is None


async def test_legacy_only_vector_cleared_before_failed_rebuild_without_profile_history(
    db_session: AsyncSession,
    catalog: dict[str, Any],
    test_settings: Settings,
) -> None:
    """Legacy-only embedding columns with zero profile history are cleared before rebuild fails."""
    from app.db.models.semantic import SemanticEmbedding
    from app.modules.semantic.embeddings.config import EmbeddingProfile
    from app.modules.semantic.embeddings.indexer import (
        SemanticEmbeddingIndexer,
        load_embedding_documents,
    )
    from app.modules.semantic.embeddings.provider import EmbeddingProviderError
    from app.modules.semantic.retrieval import hybrid_search
    from app.modules.semantic.schemas import SemanticSearchRequest

    class _FailingStubProvider:
        def __init__(self, fail_mode: str) -> None:
            self.fail_mode = fail_mode
            self.profile = EmbeddingProfile(
                provider="local_openai_compatible",
                endpoint_url="http://127.0.0.1:11434/v1/embeddings",
                model_name="legacy-only-model",
                model_version="v1",
                dimension=3,
                send_dimensions_param=False,
                allow_external=False,
                is_external_endpoint=False,
                timeout_seconds=5.0,
                batch_size=16,
                max_retries=0,
                api_key_source="none",
            )

        async def embed_texts(
            self, texts: list[str], *, content_kind: str, no_egress: bool = False
        ) -> list[list[float]]:
            if self.fail_mode == "provider_error":
                raise EmbeddingProviderError("simulated failure", code="EMBEDDING_AUTH_ERROR")
            raise RuntimeError("simulated legacy-only abort")

    ds = catalog["entity_task"]
    ds.embedding = [0.8, 0.5, 0.1]
    metric = Metric(
        dataset_id=ds.id,
        code="legacy_only_metric",
        name="旧列任务指标",
        status="certified",
        expression_sql="COUNT(city)",
        embedding=[0.8, 0.5, 0.1],
    )
    golden = GoldenSQL(
        dataset_id=ds.id,
        code="legacy_only_golden",
        question="旧列任务查询",
        sql_text="SELECT city FROM public.entity_task",
        is_verified=True,
        status="verified",
        embedding=[0.8, 0.5, 0.1],
    )
    db_session.add_all([metric, golden])
    await db_session.commit()

    # Confirm zero SemanticEmbedding history and all three docs are rebuildable (skip_reason=None).
    assert (
        await db_session.scalars(
            select(SemanticEmbedding).where(
                SemanticEmbedding.entity_id.in_([ds.id, metric.id, golden.id])
            )
        )
    ).all() == []
    docs = await load_embedding_documents(
        db_session, tenant_id=ds.tenant_id, domain_id=ds.domain_id, for_external=False
    )
    doc_by_id = {d.entity_id: d for d in docs}
    assert doc_by_id[ds.id].skip_reason is None
    assert doc_by_id[metric.id].skip_reason is None
    assert doc_by_id[golden.id].skip_reason is None

    # Abort mid-flight -> all three legacy columns MUST already be cleared and committed.
    with pytest.raises(RuntimeError, match="simulated legacy-only abort"):
        await SemanticEmbeddingIndexer(
            session=db_session,
            provider=_FailingStubProvider("crash"),  # type: ignore[arg-type]
        ).sync(mode="incremental", tenant_id=ds.tenant_id, domain_id=ds.domain_id)

    await db_session.refresh(ds)
    await db_session.refresh(metric)
    await db_session.refresh(golden)
    assert ds.embedding is None
    assert metric.embedding is None
    assert golden.embedding is None

    resp_legacy = await hybrid_search(
        db_session,
        SemanticSearchRequest(
            query="任务",
            domain_id=ds.domain_id,
            dataset_id=ds.id,
            entity_types=["dataset", "metric", "golden_sql"],
            top_k=10,
            query_embedding=[0.8, 0.5, 0.1],
        ),
        allowed_domain_ids={ds.domain_id},
        tenant_id=ds.tenant_id,
        allowed_datasource_ids={ds.datasource_id},
        settings=test_settings,
    )
    assert not any(
        h.metadata.get("channel_scores", {}).get("vector", 0.0) > 0 for h in resp_legacy.hits
    )

    # Also verify EmbeddingProviderError path clears legacy-only columns prior to failure.
    ds.embedding = [0.8, 0.5, 0.1]
    metric.embedding = [0.8, 0.5, 0.1]
    golden.embedding = [0.8, 0.5, 0.1]
    await db_session.commit()
    rep_err = await SemanticEmbeddingIndexer(
        session=db_session,
        provider=_FailingStubProvider("provider_error"),  # type: ignore[arg-type]
    ).sync(mode="incremental", tenant_id=ds.tenant_id, domain_id=ds.domain_id)
    assert rep_err.failed_count > 0
    await db_session.refresh(ds)
    await db_session.refresh(metric)
    await db_session.refresh(golden)
    assert ds.embedding is None and metric.embedding is None and golden.embedding is None


async def test_catalog_resync_preserves_manual_no_egress_on_modeled_physical_table(
    db_session: AsyncSession,
) -> None:
    """Modeled physical table with manual no_egress=True retains restriction across resyncs."""
    from app.db.models.semantic import SemanticEmbedding
    from app.modules.datasources.connectors.base import ColumnMeta, TableMeta
    from app.modules.semantic.catalog import sync_table_catalog
    from app.modules.semantic.embeddings.indexer import load_embedding_documents

    dom = Domain(code="modeled_resync_dom", name="已建模重同步域", no_egress=False)
    src = DataSource(
        name="已建模重同步库",
        engine_type="postgresql",
        credentials_encrypted="unused",
        last_test_status="ok_readonly",
        connection_meta_json={"no_egress": False},
    )
    db_session.add_all([dom, src])
    await db_session.flush()
    modeled_ds = Dataset(
        domain_id=dom.id,
        datasource_id=src.id,
        code="modeled_phys_tbl",
        name="已建模物理业务表",
        source_schema="public",
        source_table="modeled_phys_tbl",
        description="初始描述",
        columns_json=[{"name": "city", "type": "text", "comment": "所属地市"}],
        no_egress=False,
    )
    db_session.add(modeled_ds)
    await db_session.flush()

    connector = _FakeConnector(
        [
            TableMeta(
                schema_name="public",
                table_name="modeled_phys_tbl",
                table_type="table",
                comment="初始物理表注释",
                columns=[ColumnMeta(name="city", data_type="text", comment="初始地市注释")],
            )
        ]
    )
    await sync_table_catalog(
        db_session,
        connector_resolver=lambda _: connector,
        tenant_id=dom.tenant_id,
        datasource_id=src.id,
    )
    entry = await db_session.scalar(
        select(TableCatalogEntry).where(
            TableCatalogEntry.datasource_id == src.id,
            TableCatalogEntry.table_name == "modeled_phys_tbl",
        )
    )
    assert entry is not None and entry.is_modeled is True and entry.no_egress is False

    # Operator manually enables no_egress on the modeled physical table entry.
    entry.no_egress = True
    emb = SemanticEmbedding(
        tenant_id=dom.tenant_id,
        entity_type="table_catalog",
        entity_id=entry.id,
        domain_id=dom.id,
        dataset_id=modeled_ds.id,
        provider="local",
        model_name="m",
        model_version="v1",
        dimension=2,
        content_hash="h",
        status="ready",
        embedding=[0.1, 0.2],
    )
    db_session.add(emb)
    await db_session.flush()

    # Mutate physical table metadata and resync -> manual no_egress MUST stay True.
    connector._tables = [
        TableMeta(
            schema_name="public",
            table_name="modeled_phys_tbl",
            table_type="table",
            comment="更新后机密物理注释",
            columns=[ColumnMeta(name="city", data_type="text", comment="更新后地市注释")],
        )
    ]
    await sync_table_catalog(
        db_session,
        connector_resolver=lambda _: connector,
        tenant_id=dom.tenant_id,
        datasource_id=src.id,
    )
    await db_session.refresh(entry)
    await db_session.refresh(emb)
    assert entry.is_modeled is True
    assert entry.no_egress is True
    assert entry.table_comment == ""
    assert emb.status == "invalidated" and emb.embedding is None

    # External embedding loader blocks this modeled entry.
    docs = await load_embedding_documents(db_session, tenant_id=dom.tenant_id, for_external=True)
    doc_by_id = {d.entity_id: d for d in docs}
    assert doc_by_id[entry.id].skip_reason == "no_egress_policy"

    # Legacy row lacking _manual_no_egress marker fails closed on resync.
    entry.column_comments_json = []
    await db_session.flush()
    await sync_table_catalog(
        db_session,
        connector_resolver=lambda _: connector,
        tenant_id=dom.tenant_id,
        datasource_id=src.id,
    )
    await db_session.refresh(entry)
    assert entry.is_modeled is True and entry.no_egress is True
