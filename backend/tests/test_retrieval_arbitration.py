"""Two-stage arbitration through the real access engine, planner and SQL guard."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from app.core.config import Settings
from app.db.models import Dataset, DataSource, Domain, User
from app.db.models.audit import QueryTrace, QueryTraceStep
from app.db.models.semantic import BusinessRule, Dimension, GoldenSQL, Metric, TableCatalogEntry
from app.modules.access.engine import build_context
from app.modules.llm_gateway.gateway import LLMGateway
from app.modules.llm_gateway.providers import LLMRequest, LLMResponse
from app.modules.nl2sql.orchestrator import NL2SQLOrchestrator
from app.modules.nl2sql.strong_assets import recall_strong_assets
from app.modules.nl2sql.table_catalog_retrieval import run_stage1_catalog_retrieval
from app.modules.nl2sql.table_selector import select_candidate_table
from app.modules.query_guard import UserSecurityContext
from app.modules.semantic.schemas import SemanticSearchHit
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
            column_overrides={"secret_phone": "deny"},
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
    steps = {
        s.stage: s.output_payload_json
        for s in await db.scalars(
            select(QueryTraceStep).where(QueryTraceStep.query_trace_id == trace.id)
        )
    }
    assert "cold_start" not in steps
    for stage in ("retrieve", "table_selection"):
        assert "hidden_task" not in json.dumps(steps[stage])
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
    assert steps["table_selection"]["modeled_fallback"]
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
    assert tr.dataset_id == catalog["entity_task"].id
    assert steps["table_selection"]["arbitration_level"] == 3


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
