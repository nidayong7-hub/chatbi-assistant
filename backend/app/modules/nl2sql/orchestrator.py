"""Dual-track NL2SQL orchestrator with hybrid search, clarification, DLP repair, & traces."""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, BadRequestError, ForbiddenError, ServiceUnavailableError
from app.core.logging import get_request_id, redact_text
from app.db.models.audit import LLMEgressAudit, QueryTrace, QueryTraceStep
from app.db.models.datasources import DataSource
from app.db.models.semantic import Dataset, Dimension, Domain, Metric
from app.modules.access.engine import extract_column_names
from app.modules.audit.projection import can_view_dev_trace
from app.modules.catalog_policy import (
    column_grants,
    field_names,
    permitted_columns,
    physical_inventory,
    usable_metric,
)
from app.modules.datasources.connectors.base import DataSourceConnector, QueryResult
from app.modules.llm_gateway.contracts import DlpLevel, EgressBlockedError
from app.modules.llm_gateway.gateway import GatewayResult, LLMGateway
from app.modules.llm_gateway.providers import LLMProviderError
from app.modules.nl2sql.cold_start import resolve_cold_start
from app.modules.nl2sql.compiler import SpecCompileError, compile_semantic_spec
from app.modules.nl2sql.context_builder import build_planner_context
from app.modules.nl2sql.contracts import (
    AsyncJobEvent,
    CaliberBadge,
    ChatSSEEvent,
    ClarificationEvent,
    ClarificationOption,
    DimensionBinding,
    DoneEvent,
    ErrorEvent,
    InterpretationEvent,
    QueryTrack,
    ResultEvent,
    SemanticQuerySpec,
    StageEvent,
    StepTraceEvent,
    SummaryEvent,
    TimeRangeSpec,
    Track1Plan,
    Track2Required,
)
from app.modules.nl2sql.entities import (
    Resolution,
    align_planned,
    candidates,
    indexed_terms,
    mask_messages,
    resolve_entities,
)
from app.modules.nl2sql.execution import execute_inputs, guard_inputs
from app.modules.nl2sql.modeled_fallback import modeled_schema
from app.modules.nl2sql.policy_loader import (
    ResolvedDatasetBundle,
    resolve_dataset_bundle,
    resolve_domain_by_key_or_id,
)
from app.modules.nl2sql.prompts import (
    build_repair_messages,
    build_rewrite_messages,
    build_table_selection_messages,
    build_track1_spec_messages,
    build_track2_sql_messages,
)
from app.modules.nl2sql.strong_assets import recall_strong_assets
from app.modules.nl2sql.summarizer import generate_local_summary, recommend_chart_spec
from app.modules.nl2sql.switch import alternatives
from app.modules.nl2sql.table_catalog_retrieval import (
    Stage1CatalogResult,
    business_label,
    extract_core_business_terms,
    run_stage1_catalog_retrieval,
)
from app.modules.nl2sql.table_selector import (
    TableSelectionDecision,
    TableSelectionLLMOutput,
    load_authorized_datasources,
    select_candidate_table,
)
from app.modules.nl2sql.value_linker import link_filter_values, local_literals, mask_literals
from app.modules.query_guard import (
    QueryGuardError,
    SqlGlotQueryGuardrail,
    UserSecurityContext,
)
from app.modules.semantic.authz import allowed_domain_filter
from app.modules.semantic.dimensions import normalize as normalize_term
from app.modules.semantic.embeddings.provider import EmbeddingProvider
from app.modules.semantic.retrieval import hybrid_search
from app.modules.semantic.schemas import SearchEntityType, SemanticSearchHit, SemanticSearchRequest

logger = logging.getLogger("app.nl2sql.orchestrator")

MAX_REPAIR_ATTEMPTS = 2
MAX_LLM_CALLS_PER_ASK = 4
_Model = TypeVar("_Model", bound=BaseModel)

_HARD_SECURITY_CODES: frozenset[str] = frozenset(
    {
        "NON_SELECT_STATEMENT",
        "FORBIDDEN_SQL_OPERATION",
        "MULTI_STATEMENT_BLOCKED",
        "DANGEROUS_FUNCTION_BLOCKED",
        "SYSTEM_SCHEMA_BLOCKED",
        "RECURSIVE_CTE_BLOCKED",
        "LOCK_CLAUSE_BLOCKED",
        "SELECT_INTO_BLOCKED",
        "DANGEROUS_HINT_BLOCKED",
        "CONDITIONAL_COMMENT_BLOCKED",
        "CONTROL_CHAR_BLOCKED",
        "RLS_INVALID_CONFIG",
        "CLS_COLUMN_DENIED",
        "UNAUTHORIZED_TABLE",
    }
)

_REPAIRABLE_GUARD_CODES: frozenset[str] = frozenset(
    {
        "SQL_PARSE_ERROR",
        "CLS_WILDCARD_BLOCKED",
        "COLUMN_NOT_ALLOWED",
        "SQL_TRANSPILE_ERROR",
    }
)

_AMBIGUOUS_REVENUE_TERMS = ("收入", "销售额", "销售金额", "业绩", "营收")

_MODEL_COST_PER_1K: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.00015, 0.0006),
    "gpt-4o": (0.005, 0.015),
    "claude-3-5-sonnet": (0.003, 0.015),
    "claude-sonnet": (0.003, 0.015),
}

_LOCAL_FILTER_INTENT_RE = re.compile(
    r"(只看|仅看|仅限|限定|排除|不含|剔除|除了|大于|小于|超过|低于|高于|等于)",
    re.IGNORECASE,
)
_LOCAL_DETAIL_INTENT_RE = re.compile(
    r"(明细|逐笔|详情|原始记录|异常门店|异常订单|订单列表)",
    re.IGNORECASE,
)
_LOCAL_RELATIVE_TIME_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(今天|今日|\btoday\b)", re.IGNORECASE), "today"),
    (re.compile(r"(昨天|昨日|\byesterday\b)", re.IGNORECASE), "yesterday"),
    (re.compile(r"(本月|当月|\bthis month\b)", re.IGNORECASE), "this_month"),
    (re.compile(r"(上月|上个月|\blast month\b)", re.IGNORECASE), "last_month"),
    (re.compile(r"(上周(?![一二三四五六日天末])|\blast week\b)", re.IGNORECASE), "last_week"),
    (re.compile(r"(本季(?:度)?|\bthis quarter\b)", re.IGNORECASE), "this_quarter"),
    (re.compile(r"(上季(?:度)?|\blast quarter\b)", re.IGNORECASE), "last_quarter"),
    (re.compile(r"(今年|本年|\bytd\b)", re.IGNORECASE), "this_year"),
    (re.compile(r"(近30天|最近30天|(?<!\d)30天)", re.IGNORECASE), "last_30_days"),
    (re.compile(r"(近7天|最近7天|(?<!\d)7天)", re.IGNORECASE), "last_7_days"),
    (re.compile(r"(近3个月|最近3个月|(?<!\d)3个月)", re.IGNORECASE), "last_3_months"),
)
_LOCAL_UNPARSED_TIME_RE = re.compile(
    r"(\d{4}\s*[-/年]\s*\d{1,2}|\d{1,2}\s*月|本周|上周[一二三四五六日天末]|"
    r"q[1-4]|第[一二三四]季度|近\s*\d+\s*[天周月年]|去年|前年)",
    re.IGNORECASE,
)


class RewriteOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    rewritten_question: str = Field(min_length=1, max_length=2000)
    needs_rewrite: bool = False


class Track2SQLOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sql: str = Field(min_length=1, max_length=20000)
    explanation: str = Field(default="受控 SQL 探索查询", max_length=1000)


ConnectorResolver = Callable[[DataSource], DataSourceConnector]


def estimate_cost_usd(
    model_name: str | None,
    prompt_tokens: int | None,
    completion_tokens: int | None,
) -> float:
    if not prompt_tokens and not completion_tokens:
        return 0.0
    m = (model_name or "").lower()
    in_rate, out_rate = (0.001, 0.002)
    matched_key = ""
    for key, rates in _MODEL_COST_PER_1K.items():
        if key in m and len(key) > len(matched_key):
            matched_key = key
            in_rate, out_rate = rates
    cost = ((prompt_tokens or 0) / 1000.0) * in_rate + (
        (completion_tokens or 0) / 1000.0
    ) * out_rate
    return round(cost, 6)


def _sanitize_db_error_for_repair(exc: Exception) -> tuple[str, str]:
    """Map raw DB exceptions strictly to safe categorical hints (zero raw stack traces!)."""
    msg = str(exc).lower()
    if "no such column" in msg or "unknown column" in msg or "column" in msg and "exist" in msg:
        return (
            "DB_UNKNOWN_COLUMN",
            "SQL 引用了不存在的列名，请严格对照提供的表字段列表修正列名。",
        )
    if "syntax" in msg or "parser" in msg:
        return (
            "DB_SYNTAX_ERROR",
            "SQL 语法与目标数据库方言不兼容，请按目标方言重写 SELECT 语句。",
        )
    if "group by" in msg or "aggregate" in msg:
        return (
            "DB_GROUP_BY_ERROR",
            "GROUP BY 子句与 SELECT 非聚合列不匹配，请补全 GROUP BY。",
        )
    if "ambiguous" in msg:
        return (
            "DB_AMBIGUOUS_COLUMN",
            "存在歧义列名，请明确列名别名。",
        )
    return (
        "DB_QUERY_FAILED",
        "查询执行失败，请检查列名、聚合与类型转换后输出简洁有效的单表 SELECT。",
    )


def _step_event(
    *,
    step_id: uuid.UUID,
    num: int,
    span_kind: str,
    name: str,
    category: str,
    start_ms: int,
    dur_ms: int,
    status: str,
    summary: str,
    include_dev: bool,
    kv: list[list[str]] | None = None,
    sql_diff: dict[str, str] | None = None,
) -> StepTraceEvent:
    color_map = {
        "LLM": "#7C3AED",
        "RETRIEVER": "#0284C7",
        "GUARDRAIL": "#4338CA",
        "DB": "#059669",
        "PYTHON_COMPUTE": "#0D9488",
        "CHAIN": "#64748B",
    }
    color = (
        "#E11D48"
        if status == "blocked"
        else "#EA580C"
        if status == "repair"
        else "#D97706"
        if status == "error"
        else color_map.get(span_kind, "#64748B")
    )
    payload: dict[str, Any] = {
        "id": str(step_id),
        "span_kind": span_kind,
        "num": num,
        "name": name,
        "category": category,
        "start": start_ms,
        "dur": dur_ms,
        "status": status,
        "color": color,
        "isLlm": span_kind == "LLM",
        "bizSummary": summary,
        "kv": kv
        or [["执行状态", "已完成" if status == "ok" else "已处理"], ["耗时", f"{dur_ms}ms"]],
    }
    if include_dev and sql_diff is not None:
        payload["sqlDiff"] = sql_diff
    return StepTraceEvent(step=payload)


def _safe_business_interpretation(track: QueryTrack) -> str:
    if track == "track1_spec":
        return "已按认证语义口径编译并应用角色权限范围。"
    if track == "file_sandbox":
        return "已按上传文件沙箱口径处理（明细不出网）。"
    return "已按授权探索口径处理并应用安全保护。"


def _detect_clarification(
    *,
    question: str,
    hits: list[SemanticSearchHit],
    bundle: ResolvedDatasetBundle | None,
    has_explicit_clarification_choice: bool = False,
) -> ClarificationEvent | None:
    """Detect genuinely ambiguous user intents and emit structured clarification options."""
    if has_explicit_clarification_choice:
        return None
    q_norm = question.strip().lower()

    # 1. Explicit ambiguous revenue/sales question when multiple distinct revenue metrics exist
    if bundle is not None:
        active_metrics = [
            m
            for m in bundle.metrics
            if m.is_active and (m.compute_mode != "python" or m.status == "certified")
        ]
        metric_codes = {m.code.lower(): m for m in active_metrics}
        has_gmv = any("gmv" in k for k in metric_codes)
        has_net = any("net" in k for k in metric_codes)
        exact_gmv = any(w in q_norm for w in ("gmv", "含税", "毛额", "流水", "扣减退款前"))
        exact_net = any(w in q_norm for w in ("净", "net", "实际", "到手", "扣退款"))
        if (
            has_gmv
            and has_net
            and any(term in question for term in _AMBIGUOUS_REVENUE_TERMS)
            and not exact_gmv
            and not exact_net
        ):
            gmv_m = next(m for k, m in metric_codes.items() if "gmv" in k)
            net_m = next(m for k, m in metric_codes.items() if "net" in k)
            return ClarificationEvent(
                question="存在多个已认证指标口径，请选择您要查看的口径。",
                options=[
                    ClarificationOption(
                        label=business_label(gmv_m.name, gmv_m.code, fallback="业务指标")
                        + "（未扣退款）",
                        value=str(gmv_m.id),
                        metric_id=str(gmv_m.id),
                    ),
                    ClarificationOption(
                        label=business_label(net_m.name, net_m.code, fallback="业务指标")
                        + "（扣减退款）",
                        value=str(net_m.id),
                        metric_id=str(net_m.id),
                    ),
                ],
            )

    # 2. Competing top datasets with nearly equal scores
    ds_hits: list[SemanticSearchHit] = []
    seen_ds_ids: set[uuid.UUID] = set()
    for h in hits:
        if h.entity_type == "dataset" and h.id not in seen_ds_ids:
            seen_ds_ids.add(h.id)
            ds_hits.append(h)
    if len(ds_hits) >= 2 and abs(ds_hits[0].score - ds_hits[1].score) <= 0.05 and bundle is None:
        return ClarificationEvent(
            question="检测到多个相关性相近的数据集，请选择要分析的目标数据集：",
            options=[
                ClarificationOption(
                    label=business_label(h.name, h.code or ""),
                    value=str(h.id),
                    anchored_table=str(h.id),
                )
                for h in ds_hits[:3]
            ],
        )

    # 3. Very short/vague question with zero metric or dataset hits
    if len(q_norm) <= 4 and not hits:
        return ClarificationEvent(
            question="您的问题较为简短，请补充想查询的指标、维度或时间范围：",
            options=[
                ClarificationOption(label="近30天 GMV 按大区", value="查询近30天各区域 GMV"),
                ClarificationOption(label="上月净营收按城市", value="查询上月各城市净营收"),
            ],
        )

    return None


def _build_local_spec_fallback(
    question: str,
    bundle: ResolvedDatasetBundle,
    metric_hits: list[SemanticSearchHit],
    dim_hits: list[SemanticSearchHit],
) -> tuple[SemanticQuerySpec, list[str]]:
    """Deterministic local Track 1 spec builder used when no_egress=True or offline.

    Returns (spec, unsupported_reasons). Callers MUST NOT silently execute the spec
    if unsupported_reasons is non-empty (prevents silently dropping filters/time/detail).
    """
    q_lower = question.lower()
    active_metrics = [
        m
        for m in bundle.metrics
        if m.is_active and (m.compute_mode != "python" or m.status == "certified")
    ]
    active_dims = [d for d in bundle.dimensions if d.is_active]
    unsupported: list[str] = []

    if _LOCAL_DETAIL_INTENT_RE.search(question):
        unsupported.append("明细/逐笔记录查询")
    if _LOCAL_FILTER_INTENT_RE.search(question):
        unsupported.append("显式筛选、排除条件")

    chosen_metrics: list[str] = []
    for h in metric_hits:
        if h.dataset_id == bundle.dataset.id and h.code and h.code not in chosen_metrics:
            chosen_metrics.append(h.code)
            if len(chosen_metrics) >= 2:
                break
    if not chosen_metrics:
        for m in active_metrics:
            if m.code.lower() in q_lower or m.name.lower() in q_lower:
                chosen_metrics.append(m.code)
    if not chosen_metrics and active_metrics:
        chosen_metrics.append(active_metrics[0].code)

    chosen_dims: list[str] = []
    for h in dim_hits:
        if h.dataset_id == bundle.dataset.id and h.code and h.code not in chosen_dims:
            chosen_dims.append(h.code)
            if len(chosen_dims) >= 2:
                break
    if not chosen_dims:
        for d in active_dims:
            if d.is_time_dimension:
                continue
            if (
                d.code.lower() in q_lower
                or d.name.lower() in q_lower
                or any(s.lower() in q_lower for s in (d.synonyms_json or []))
            ):
                chosen_dims.append(d.code)
                if len(chosen_dims) >= 2:
                    break

    # Detect unmapped enum values from dimension dictionaries (e.g. "上海", "华东")
    for d in active_dims:
        for enum_val in d.enum_values_json or []:
            val_str = str(enum_val).strip()
            if len(val_str) >= 2 and val_str.lower() in q_lower:
                unsupported.append("维度值筛选")
                break

    time_range: TimeRangeSpec | None = None
    matched_time_expr = False
    has_unparsed_time = bool(_LOCAL_UNPARSED_TIME_RE.search(question))
    matched_rel_key: str | None = None
    for pat, rel_key in _LOCAL_RELATIVE_TIME_PATTERNS:
        if pat.search(question):
            matched_rel_key = rel_key
            break

    # If the question matches a more specific unparsed pattern (e.g. "近17天", "上周一"),
    # do NOT downgrade it to a coarse relative range like "last_7_days" or "last_week".
    if matched_rel_key is not None and not (
        matched_rel_key in ("last_7_days", "last_30_days", "last_3_months", "last_week")
        and has_unparsed_time
    ):
        if bundle.dataset.default_time_column:
            time_range = TimeRangeSpec(
                column=bundle.dataset.default_time_column,
                relative=matched_rel_key,
            )
            matched_time_expr = True
        else:
            unsupported.append("时间范围条件（数据集未配置默认时间字段）")

    if not matched_time_expr and has_unparsed_time:
        unsupported.append("复杂或绝对时间范围")

    top = re.search(r"(?:top|前)\s*(\d+)", q_lower)
    comparisons = [kind for label, kind in [("同比", "yoy"), ("环比", "mom")] if label in question]
    if top and (len(top[1]) > 5 or not 1 <= int(top[1]) <= 10000):
        unsupported.append("TopN 数量应介于 1 和 10000")
        top = None
    if comparisons and not time_range:
        unsupported.append("同环比需要时间范围")
        comparisons = []
    # Deduplicate while preserving order
    dedup_unsupported = list(dict.fromkeys(unsupported))

    order_by = [{"field": chosen_metrics[0], "direction": "desc"}] if chosen_metrics else []
    dataset_name = bundle.dataset.code
    spec = SemanticQuerySpec.model_validate(
        {
            "dataset": dataset_name,
            "metrics": chosen_metrics,
            "dimensions": chosen_dims,
            "filters": [],
            "time_range": time_range.model_dump() if time_range else None,
            "order_by": order_by,
            "limit": 100,
            "top_n": int(top[1]) if top else None,
            "comparisons": comparisons,
            "share": "占比" in question,
        }
    )
    return spec, dedup_unsupported


def _initial_track(bundle: ResolvedDatasetBundle, track_hint: str | None) -> QueryTrack:
    if bundle.datasource.engine_type.lower() == "duckdb":
        return "file_sandbox"
    if bundle.unmodeled or (track_hint == "track2_sql" and bundle.dataset.allow_track2_sql):
        return "track2_sql"
    return "track1_spec"


def _normalize_row_values(rows: list[list[Any]]) -> list[list[Any]]:
    """Ensure rows contain strictly JSON-serializable scalars."""
    out: list[list[Any]] = []
    for row in rows:
        norm_row: list[Any] = []
        for v in row:
            if v is None or isinstance(v, (bool, int, float, str)):
                norm_row.append(v)
            else:
                norm_row.append(str(v))
        out.append(norm_row)
    return out


class NL2SQLOrchestrator:
    """Orchestrates end-to-end dual-track NL2SQL with Langfuse-style QueryTrace auditing."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        connector_resolver: ConnectorResolver,
        llm_gateway: LLMGateway | None = None,
        guardrail: SqlGlotQueryGuardrail | None = None,
        llm_configured: bool = False,
        sql_model: str = "",
        settings: Settings | None = None,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self._session = session
        self._connector_resolver = connector_resolver
        self._llm = llm_gateway
        self._guardrail = guardrail or SqlGlotQueryGuardrail()
        self._llm_configured = llm_configured
        self._sql_model = sql_model
        self._settings = settings
        self._embedding_provider = embedding_provider

    async def _next_step_order(self, trace_id: uuid.UUID) -> int:
        val = (
            await self._session.execute(
                select(func.max(QueryTraceStep.step_order)).where(
                    QueryTraceStep.query_trace_id == trace_id
                )
            )
        ).scalar()
        return int(val or 0) + 1

    async def _add_step(
        self,
        trace_id: uuid.UUID,
        *,
        parent_step_id: uuid.UUID | None = None,
        span_kind: str,
        name: str,
        stage: str,
        status: str,
        start_offset_ms: int,
        duration_ms: int,
        summary: str,
        before_sql: str | None = None,
        after_sql: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        input_payload: Any | None = None,
        output_payload: Any | None = None,
        output_format: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> QueryTraceStep:
        order = await self._next_step_order(trace_id)
        step = QueryTraceStep(
            query_trace_id=trace_id,
            parent_step_id=parent_step_id,
            span_kind=span_kind,
            step_order=order,
            name=name,
            stage=stage,
            status=status,
            start_offset_ms=start_offset_ms,
            duration_ms=duration_ms,
            summary=summary,
            before_sql=before_sql,
            after_sql=after_sql,
            error_code=error_code,
            error_message=error_message,
            input_payload_json=input_payload,
            output_payload_json=output_payload,
            output_format=output_format,
            attributes_json=attributes or {},
        )
        self._session.add(step)
        await self._session.flush()
        return step

    async def _enrich_llm_step(
        self,
        gw_result: GatewayResult,
        *,
        start_offset_ms: int,
        parent_step_id: uuid.UUID | None = None,
    ) -> QueryTraceStep | None:
        if gw_result.trace_step_id is None:
            return None
        step = await self._session.get(QueryTraceStep, gw_result.trace_step_id)
        if step is None:
            return None
        if parent_step_id is not None:
            step.parent_step_id = parent_step_id
        step.start_offset_ms = start_offset_ms
        step.ttft_ms = gw_result.response.ttft_ms or max(1, gw_result.response.latency_ms // 3)
        step.cost_usd = estimate_cost_usd(
            gw_result.response.model,
            gw_result.response.prompt_tokens,
            gw_result.response.completion_tokens,
        )
        await self._session.flush()
        return step

    async def _resolve_latest_dlp_count(self, trace_id: uuid.UUID) -> int:
        res = await self._session.execute(
            select(func.sum(LLMEgressAudit.redaction_count)).where(
                LLMEgressAudit.query_trace_id == trace_id
            )
        )
        return int(res.scalar() or 0)

    async def _find_open_entity_dataset_ids(
        self,
        *,
        question: str,
        user_ctx: UserSecurityContext,
        domain_obj: Domain | None,
        datasource_id: uuid.UUID | None,
        allowed_datasource_ids: set[uuid.UUID] | None = None,
    ) -> set[uuid.UUID]:
        """Return authorized dataset IDs matching the local open-entity index."""
        tenant_id = user_ctx.effective_tenant_id
        stmt = (
            select(Dimension, Dataset.id)
            .join(Dataset, Dataset.id == Dimension.dataset_id)
            .join(Domain, Domain.id == Dataset.domain_id)
            .where(
                Dataset.tenant_id == tenant_id,
                Domain.tenant_id == tenant_id,
                Dimension.tenant_id == tenant_id,
                Dataset.is_active.is_(True),
                Domain.is_active.is_(True),
                Dimension.is_active.is_(True),
                Dimension.value_mode == "open_entity",
            )
        )
        if datasource_id is not None:
            stmt = stmt.where(Dataset.datasource_id == datasource_id)
        if allowed_datasource_ids is not None:
            if not allowed_datasource_ids:
                return set()
            stmt = stmt.where(Dataset.datasource_id.in_(allowed_datasource_ids))
        if domain_obj is not None:
            stmt = stmt.where(Dataset.domain_id == domain_obj.id)
        if user_ctx.scopes is not None:
            stmt = stmt.where(Dataset.id.in_(list(user_ctx.scopes)))
        else:
            if not user_ctx.allowed_domain_ids:
                return set()
            stmt = stmt.where(Dataset.domain_id.in_(user_ctx.allowed_domain_ids))
        rows = list((await self._session.execute(stmt)).all())
        if user_ctx.scopes is not None:
            grants = column_grants(user_ctx)
            rows = [
                row
                for row in rows
                if (cols := extract_column_names(row[0].column_expr))
                and cols <= {name.casefold() for name in grants.get(row[1], set())}
            ]
        if not rows:
            return set()

        dim_to_ds: dict[uuid.UUID, uuid.UUID] = {dim.id: ds_id for dim, ds_id in rows}
        matched_ds_ids: set[uuid.UUID] = {
            dim_to_ds[dim_id]
            for dim_id, _, _ in await indexed_terms(
                self._session, question, list(dim_to_ds.keys()), tenant_id=tenant_id
            )
        }
        if not matched_ds_ids:
            q_norm = normalize_term(question)
            frags = re.findall(r"""[“"‘']([^”"’']{2,128})[”"’']""", q_norm)
            frags += re.findall(r"[a-z][a-z0-9._%+-]*(?:\s+[a-z0-9._%+-]+)*", q_norm)
            frags = list(dict.fromkeys(f.strip() for f in frags if len(f.strip()) >= 3))[:8]
            for frag in frags:
                for dim, ds_id in rows:
                    if ds_id in matched_ds_ids:
                        continue
                    exact_or_contains, _ = await candidates(self._session, dim, frag)
                    if exact_or_contains:
                        matched_ds_ids.add(ds_id)
                if matched_ds_ids:
                    break
        return matched_ds_ids

    async def stream_ask(
        self,
        *,
        question: str,
        user_ctx: UserSecurityContext,
        session_id: uuid.UUID | None = None,
        domain_code: str | None = None,
        domain_id: uuid.UUID | None = None,
        datasource_id: uuid.UUID | None = None,
        anchored_table: str | None = None,
        dataset_ref: str | None = None,
        dataset_id: uuid.UUID | None = None,
        dataset_id_is_session: bool = False,
        track_hint: str | None = None,
        history: list[dict[str, str]] | None = None,
        clarification_selected: bool = False,
        selected_metric_id: uuid.UUID | None = None,
        bindings: list[DimensionBinding] | None = None,
        on_complete: Callable[[dict[str, Any]], Any] | None = None,
    ) -> AsyncIterator[ChatSSEEvent]:
        """Run the full dual-track NL2SQL pipeline, yielding typed SSE events."""
        req_id = get_request_id()
        include_dev = can_view_dev_trace(user_ctx)
        t_start = time.perf_counter()

        def _offset() -> int:
            return max(0, int((time.perf_counter() - t_start) * 1000))

        trace = QueryTrace(
            tenant_id=user_ctx.effective_tenant_id,
            access_stamp=user_ctx.stamp,
            request_id=req_id,
            user_id=user_ctx.user_id,
            session_id=session_id,
            question="[待权限校验]",
            track="track1_spec",
            guard_status="pending",
            execution_status="running",
            llm_call_count=0,
            is_recompute=False,
        )
        self._session.add(trace)
        await self._session.flush()
        trace_id_str = str(trace.id)
        step_num = 0
        calls_used = 0
        root_step = await self._add_step(
            trace.id,
            span_kind="CHAIN",
            name="NL2SQL 问数编排",
            stage="pipeline",
            status="ok",
            start_offset_ms=0,
            duration_ms=0,
            summary="端到端双轨问数执行链路",
            input_payload={
                "has_history": bool(history),
                "domain_scope": domain_code or (str(domain_id) if domain_id else None),
                "datasource_scope": str(datasource_id) if datasource_id else None,
                "has_explicit_anchor": bool(anchored_table or dataset_ref),
                "has_dataset_id": dataset_id is not None,
                "dataset_id_is_session": dataset_id_is_session,
                "track_hint": track_hint,
            }
            if include_dev
            else None,
            attributes={"include_dev": include_dev},
        )

        fallback_steps: list[QueryTraceStep] = []

        def finish_fallback(state: str) -> None:
            # Reassign JSON values so SQLAlchemy persists each span independently.
            for step in fallback_steps:
                payload = step.output_payload_json
                if not payload:
                    continue
                update = {"modeled_fallback_status": state, "modeled_fallback": state == "executed"}
                if isinstance(payload.get("two_stage_retrieval"), dict):
                    update = {"two_stage_retrieval": {**payload["two_stage_retrieval"], **update}}
                step.output_payload_json = {**payload, **update}
            fallback_steps.clear()

        def _finalize_root(
            status: str,
            *,
            summary: str | None = None,
            output_payload: dict[str, Any] | None = None,
            error_code: str | None = None,
        ) -> None:
            finish_fallback("failed" if status == "error" else "blocked")
            root_step.duration_ms = max(1, _offset())
            root_step.status = status
            if summary:
                root_step.summary = summary
            if error_code:
                root_step.error_code = error_code
            if include_dev and output_payload is not None:
                root_step.output_payload_json = output_payload

        async def call_llm(
            *, response_model: type[_Model], messages: list[dict[str, Any]], **kwargs: Any
        ) -> tuple[_Model, GatewayResult]:
            nonlocal calls_used
            if calls_used >= MAX_LLM_CALLS_PER_ASK or not self._llm:
                raise ServiceUnavailableError(
                    "单问模型调用预算已用尽。", code="LLM_BUDGET_EXHAUSTED"
                )
            # Account for failed calls too. Provider retries would escape this budget.
            assert bundle is not None
            await mask_messages(self._session, bundle, messages)
            calls_used += 1
            return await self._llm.structured_json(
                response_model=response_model,
                messages=messages,
                max_retries=0,
                tenant_id=user_ctx.effective_tenant_id,
                **kwargs,
            )

        async def route_step(reason: str, *, cold: bool = False) -> StepTraceEvent:
            nonlocal step_num
            step_num += 1
            attrs = {
                "from_track": "unmodeled" if cold else "track1_spec",
                "to_track": "track2_sql",
                "fallback_reason": reason,
                "llm_calls_used": calls_used,
                "llm_budget_max": MAX_LLM_CALLS_PER_ASK,
            }
            summary = (
                "未匹配语义层，使用单表受控 SQL。"
                if cold
                else "语义规范无法完整表达，已切换到受控 SQL。"
            )
            step = await self._add_step(
                trace.id,
                parent_step_id=root_step.id,
                span_kind="CHAIN",
                name="双轨路由降级说明",
                stage="route_fallback",
                status="ok",
                start_offset_ms=_offset(),
                duration_ms=1,
                summary=summary,
                input_payload={"from_track": attrs["from_track"], "reason": reason}
                if include_dev
                else None,
                output_payload=attrs if include_dev else None,
                attributes=attrs,
            )
            return _step_event(
                step_id=step.id,
                num=step_num,
                span_kind="CHAIN",
                name=step.name,
                category="prep",
                start_ms=step.start_offset_ms,
                dur_ms=1,
                status="ok",
                summary=summary,
                include_dev=include_dev,
                kv=[[k, str(v)] for k, v in attrs.items()] if include_dev else None,
            )

        final_meta: dict[str, Any] = {
            "query_trace_id": trace.id,
            "status": "failed",
            "summary": "",
        }

        try:
            # Resolve domain scope first (fail-closed RBAC)
            domain_obj = await resolve_domain_by_key_or_id(
                self._session,
                domain_id=domain_id,
                domain_code=domain_code,
                user_ctx=user_ctx,
            )

            rewritten_question = question.strip()
            # Resolve access and egress policy before any external rewrite.
            # STAGE 1: Per-type Hybrid Semantic Retrieval + Multi-Candidate Selection
            # --------------------------------------------------------------
            yield StageEvent(stage="retrieve", message="权限裁剪与混合语义检索")
            step_num += 1
            s2_start = _offset()
            per_type_limits: dict[SearchEntityType, int] = {
                "dataset": 12,
                "metric": 20,
                "dimension": 20,
                "business_rule": 15,
                "golden_sql": 12,
            }
            allowed_ds_ids, ds_filter_stats = await load_authorized_datasources(
                self._session,
                user_ctx=user_ctx,
                datasource_id=datasource_id,
            )
            eff_reliable_vec = (
                float(self._settings.embedding_reliable_vector_threshold)
                if self._settings is not None
                else 0.62
            )
            can_user_unmodeled = user_ctx.permits("chat:unmodeled_query")
            allow_unmodeled_fallback = False
            scope_no_egress = bool(domain_obj and domain_obj.no_egress)
            selected_metric = None
            if selected_metric_id is not None:
                selected_metric = await self._session.scalar(
                    select(Metric)
                    .where(
                        Metric.id == selected_metric_id,
                        Metric.tenant_id == user_ctx.effective_tenant_id,
                        Metric.is_active.is_(True),
                        Metric.status == "certified",
                    )
                    .execution_options(populate_existing=True)
                )
                if not selected_metric or (dataset_id and selected_metric.dataset_id != dataset_id):
                    raise ForbiddenError("所选指标不可用，请重新选择。", code="METRIC_UNAVAILABLE")
                dataset_id = selected_metric.dataset_id
                clarification_selected = True
                track_hint = "track1_spec"
                scope_no_egress |= selected_metric.no_egress
            # Fail-closed consistency check for explicit domain / dataset / datasource scope
            # BEFORE any external embedding or LLM call.
            if dataset_id is not None:
                explicit_ds = (
                    await self._session.execute(
                        select(Dataset).where(
                            Dataset.id == dataset_id,
                            Dataset.tenant_id == user_ctx.effective_tenant_id,
                        )
                    )
                ).scalar_one_or_none()
                if explicit_ds is not None:
                    if domain_obj is not None and explicit_ds.domain_id != domain_obj.id:
                        raise BadRequestError(
                            "指定的数据集不属于所选主题域",
                            code="DOMAIN_DATASET_MISMATCH",
                        )
                    if datasource_id is not None and explicit_ds.datasource_id != datasource_id:
                        raise BadRequestError(
                            "指定的数据集不属于所选数据源",
                            code="DATASOURCE_DATASET_MISMATCH",
                        )
                    if explicit_ds.no_egress:
                        scope_no_egress = True
                    parent_dom = (
                        await self._session.execute(
                            select(Domain).where(
                                Domain.id == explicit_ds.domain_id,
                                Domain.tenant_id == user_ctx.effective_tenant_id,
                            )
                        )
                    ).scalar_one_or_none()
                    if parent_dom is not None and parent_dom.no_egress:
                        scope_no_egress = True
                    parent_src = (
                        await self._session.execute(
                            select(DataSource).where(
                                DataSource.id == explicit_ds.datasource_id,
                                DataSource.tenant_id == user_ctx.effective_tenant_id,
                            )
                        )
                    ).scalar_one_or_none()
                    if parent_src is not None and (parent_src.connection_meta_json or {}).get(
                        "no_egress"
                    ):
                        scope_no_egress = True
            if allowed_ds_ids:
                ds_scope_rows = list(
                    (
                        await self._session.execute(
                            select(DataSource).where(
                                DataSource.tenant_id == user_ctx.effective_tenant_id,
                                DataSource.id.in_(allowed_ds_ids),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                if any((d.connection_meta_json or {}).get("no_egress") for d in ds_scope_rows):
                    scope_no_egress = True
                if can_user_unmodeled and not (domain_obj and domain_obj.no_egress):
                    allow_unmodeled_fallback = any(
                        d.allow_unmodeled_query
                        and d.engine_type.lower() != "duckdb"
                        and not (d.connection_meta_json or {}).get("no_egress")
                        for d in ds_scope_rows
                    )
            if not scope_no_egress:
                # Check candidate domains/datasets for ANY no_egress flag before calling embeddings.
                dom_filter = allowed_domain_filter(user_ctx)
                dom_ne_stmt = select(Domain.id).where(
                    Domain.tenant_id == user_ctx.effective_tenant_id,
                    Domain.is_active.is_(True),
                    Domain.no_egress.is_(True),
                )
                ds_ne_stmt = select(Dataset.id).where(
                    Dataset.tenant_id == user_ctx.effective_tenant_id,
                    Dataset.is_active.is_(True),
                    Dataset.no_egress.is_(True),
                )
                if domain_obj is not None:
                    dom_ne_stmt = dom_ne_stmt.where(Domain.id == domain_obj.id)
                    ds_ne_stmt = ds_ne_stmt.where(Dataset.domain_id == domain_obj.id)
                elif dom_filter is not None:
                    if not dom_filter:
                        dom_ne_stmt = dom_ne_stmt.where(Domain.id.in_([]))
                        ds_ne_stmt = ds_ne_stmt.where(Dataset.domain_id.in_([]))
                    else:
                        dom_ne_stmt = dom_ne_stmt.where(Domain.id.in_(dom_filter))
                        ds_ne_stmt = ds_ne_stmt.where(Dataset.domain_id.in_(dom_filter))
                if dataset_id is not None:
                    ds_ne_stmt = ds_ne_stmt.where(Dataset.id == dataset_id)
                elif user_ctx.scopes is not None:
                    ds_ne_stmt = ds_ne_stmt.where(Dataset.id.in_(list(user_ctx.scopes) or []))
                if (await self._session.execute(dom_ne_stmt.limit(1))).first() is not None or (
                    await self._session.execute(ds_ne_stmt.limit(1))
                ).first() is not None:
                    scope_no_egress = True

            core_terms = extract_core_business_terms(rewritten_question)
            stage1_res = Stage1CatalogResult(core_terms=core_terms)
            explicit_scope = bool(anchored_table or dataset_ref or dataset_id is not None)
            bypass: list[SemanticSearchHit] = []
            grants = column_grants(user_ctx) if user_ctx.scopes is not None else None
            explicit_bundle = None
            if explicit_scope:
                # Reauthorize before any embedding, including opaque clarification choices.
                try:
                    explicit_bundle = await resolve_dataset_bundle(
                        self._session,
                        user_ctx=user_ctx,
                        datasource_id=datasource_id,
                        domain_id=domain_obj.id if domain_obj else None,
                        dataset_ref=anchored_table or dataset_ref,
                        dataset_id=None if anchored_table or dataset_ref else dataset_id,
                        require_datasource_ready=False,
                    )
                    scope_no_egress |= explicit_bundle.no_egress
                    if selected_metric:
                        ds = explicit_bundle.dataset
                        visible = {
                            n.casefold()
                            for n in permitted_columns(ds, (grants or {}).get(ds.id, set()))
                        }
                        explicit_sensitive: set[str] = set()
                        for dim in explicit_bundle.dimensions:
                            if dim.is_sensitive or dim.no_egress:
                                extracted = extract_column_names(dim.column_expr)
                                if extracted is None:
                                    explicit_sensitive.update(field_names(ds))
                                    visible.clear()
                                else:
                                    explicit_sensitive.update(extracted)
                                    visible -= extracted
                        explicit_phys, _ = physical_inventory(explicit_bundle.catalog_entry)
                        explicit_cls_restricted = {
                            rule.column_name.casefold()
                            for rule in explicit_bundle.cls_rules
                            if rule.action != "allow"
                        }
                        explicit_denied = (
                            explicit_phys
                            | field_names(ds)
                            | explicit_cls_restricted
                            | explicit_sensitive
                        ) - visible
                        explicit_denied |= explicit_sensitive | explicit_cls_restricted
                        if (
                            selected_metric.dataset_id != ds.id
                            or ds.datasource_id not in allowed_ds_ids
                            or not usable_metric(
                                selected_metric,
                                visible,
                                denied=explicit_denied,
                                dialect=explicit_bundle.dialect,
                            )
                        ):
                            raise ForbiddenError(
                                "所选指标不可用，请重新选择。", code="METRIC_UNAVAILABLE"
                            )
                        # Resolve subsequent stages by the verified dataset UUID only.
                        anchored_table = dataset_ref = None
                except AppError as exc:
                    if selected_metric or not anchored_table or exc.code != "DATASET_NOT_FOUND":
                        raise
                    # Unmodeled anchors are checked locally by cold_start before planning.
            if not explicit_scope or (clarification_selected and explicit_bundle):
                bypass = await recall_strong_assets(
                    self._session,
                    question=rewritten_question,
                    user_ctx=user_ctx,
                    domain=domain_obj,
                    allowed_datasource_ids=allowed_ds_ids,
                    dataset_id=explicit_bundle.dataset.id if explicit_bundle else None,
                )
                scope_no_egress |= any(h.no_egress for h in bypass)
            if not explicit_scope:
                if bypass:
                    core_terms = bypass[0].metadata["residual_terms"] or core_terms
                stage1_res = await run_stage1_catalog_retrieval(
                    self._session,
                    question=rewritten_question,
                    entity_terms=core_terms,
                    tenant_id=user_ctx.effective_tenant_id,
                    domain_obj=domain_obj,
                    allowed_dataset_ids=set(user_ctx.scopes)
                    if user_ctx.scopes is not None
                    else None,
                    allowed_domain_ids=allowed_domain_filter(user_ctx),
                    datasource_id=datasource_id,
                    allowed_datasource_ids=allowed_ds_ids,
                    settings=self._settings,
                    embedding_provider=self._embedding_provider,
                    query_no_egress=scope_no_egress,
                    grants=grants,
                )

            scope_no_egress |= any(e.no_egress for e in stage1_res.entries_by_dataset_id.values())
            stage2_allowed_dataset_ids = (
                set(user_ctx.scopes) if user_ctx.scopes is not None else None
            )
            if explicit_bundle:
                stage2_allowed_dataset_ids = {explicit_bundle.dataset.id}
            skip_stage2_for_cold_start = explicit_scope and explicit_bundle is None
            if stage1_res.catalog_available:
                if stage1_res.preferred_route == "modeled" and stage1_res.scoped_dataset_ids:
                    if stage2_allowed_dataset_ids is None:
                        stage2_allowed_dataset_ids = set(stage1_res.scoped_dataset_ids)
                    else:
                        stage2_allowed_dataset_ids.intersection_update(
                            stage1_res.scoped_dataset_ids
                        )
                elif stage1_res.preferred_route in ("unmodeled_cold_start", "clarify_scope"):
                    skip_stage2_for_cold_start = True

            search_filter_stats: dict[str, int] = {}
            search_req = SemanticSearchRequest(
                query=rewritten_question[:500],
                domain_id=domain_obj.id if domain_obj else None,
                entity_types=["dataset", "metric", "dimension", "business_rule", "golden_sql"],
                top_k=12,
                include_unverified=False,
            )
            if skip_stage2_for_cold_start:
                from app.modules.semantic.schemas import SemanticSearchResponse

                search_resp = SemanticSearchResponse(
                    query=search_req.query,
                    backend="table_catalog_stage1",
                    hits=[],
                    total=0,
                    vector_status=stage1_res.vector_status,
                    degradation_reason=stage1_res.degradation_reason,
                    channels=stage1_res.channels,
                    fusion_summary={
                        "method": "rrf",
                        "rrf_k": 60,
                        "active_channels": ["keyword", "fuzzy"]
                        + (["vector"] if stage1_res.vector_status == "used" else []),
                        "pre_dedup": 0,
                        "post_dedup": 0,
                        "reranked_count": 0,
                        "final_hits": 0,
                    },
                )
            else:
                search_resp = await hybrid_search(
                    self._session,
                    search_req,
                    tenant_id=user_ctx.effective_tenant_id,
                    allowed_domain_ids=allowed_domain_filter(user_ctx),
                    datasource_id=datasource_id,
                    allowed_datasource_ids=allowed_ds_ids,
                    allowed_dataset_ids=stage2_allowed_dataset_ids,
                    per_type_limits=per_type_limits,
                    filter_stats=search_filter_stats,
                    settings=self._settings,
                    embedding_provider=self._embedding_provider,
                    query_no_egress=scope_no_egress,
                    grants=grants,
                    core_terms=core_terms,
                )
            bypass_ids = {(h.entity_type, h.id) for h in bypass}
            hits = [
                *bypass,
                *(h for h in search_resp.hits if (h.entity_type, h.id) not in bypass_ids),
            ]
            if selected_metric:
                hits = [
                    h
                    for h in hits
                    if h.entity_type not in {"metric", "golden_sql"} or h.id == selected_metric.id
                ]
            metric_hits = [h for h in hits if h.entity_type == "metric"]
            dim_hits = [h for h in hits if h.entity_type == "dimension"]
            rule_hits = [h for h in hits if h.entity_type == "business_rule"]
            golden_hits = [h for h in hits if h.entity_type == "golden_sql"]
            dataset_hits = [h for h in hits if h.entity_type == "dataset"]

            open_entity_ds_ids: set[uuid.UUID] = set()
            if not anchored_table and not dataset_ref and dataset_id is None:
                open_entity_ds_ids = await self._find_open_entity_dataset_ids(
                    question=rewritten_question,
                    user_ctx=user_ctx,
                    domain_obj=domain_obj,
                    datasource_id=datasource_id,
                    allowed_datasource_ids=allowed_ds_ids,
                )

            if stage1_res.scoped_dataset_ids is not None:
                open_entity_ds_ids.intersection_update(stage1_res.scoped_dataset_ids)

            selector_llm_records: list[tuple[GatewayResult, int]] = []
            selector_enabled = (
                bool(self._settings.table_selector_llm_enabled)
                if self._settings is not None
                else True
            )
            selector_margin = (
                float(self._settings.table_selector_llm_margin)
                if self._settings is not None
                else 0.10
            )
            selector_min_score = (
                float(self._settings.table_selector_llm_min_score)
                if self._settings is not None
                else 0.15
            )
            selector_max_cands = (
                int(self._settings.table_selector_llm_max_candidates)
                if self._settings is not None
                else 5
            )
            selector_min_conf = (
                float(self._settings.table_selector_llm_min_confidence)
                if self._settings is not None
                else 0.70
            )

            async def _llm_select_callback(
                cand_summaries: list[dict[str, Any]],
                signals_dict: dict[str, Any],
                ref_tables: list[str],
                eff_dlp: str,
                cand_dom_ids: list[uuid.UUID],
                cand_ds_ids: list[uuid.UUID],
            ) -> tuple[TableSelectionLLMOutput | None, str | None, str | None]:
                nonlocal calls_used
                if (
                    self._llm is None
                    or not self._llm_configured
                    or calls_used >= MAX_LLM_CALLS_PER_ASK
                ):
                    return None, "LLM_UNAVAILABLE_OR_BUDGET", "模型不可用或调用预算已用尽"
                sel_t0 = _offset()
                calls_used += 1
                safe_dlp: DlpLevel = (
                    eff_dlp  # type: ignore[assignment]
                    if eff_dlp in ("L1", "L2", "L3")
                    else "L1"
                )
                sel_msgs = build_table_selection_messages(
                    question=rewritten_question[:500],
                    candidates=cand_summaries,
                    signals=signals_dict,
                )
                try:
                    sel_out, sel_gw = await self._llm.structured_json(
                        response_model=TableSelectionLLMOutput,
                        messages=sel_msgs,
                        dlp_level=safe_dlp,
                        domain_id=cand_dom_ids[0] if len(cand_dom_ids) == 1 else None,
                        dataset_id=cand_ds_ids[0] if len(cand_ds_ids) == 1 else None,
                        referenced_tables=ref_tables,
                        metadata={"content_kind": "schema"},
                        user_id=user_ctx.user_id,
                        query_trace_id=trace.id,
                        stage="table_selection_llm",
                        step_name="受限大模型辅助选表（仅候选范围）",
                        request_id=req_id,
                        max_retries=0,
                    )
                except (EgressBlockedError, LLMProviderError, ServiceUnavailableError) as exc:
                    return None, exc.code, redact_text(exc.detail)
                selector_llm_records.append((sel_gw, sel_t0))
                return sel_out, None, None

            if (
                not bypass
                and stage1_res.catalog_available
                and stage1_res.preferred_route == "unmodeled_cold_start"
                and allow_unmodeled_fallback
            ):
                selection = TableSelectionDecision(
                    branch="cold_start_catalog",
                    selected_bundle=None,
                    filtered_out_summary=dict(ds_filter_stats or {}),
                    notes=["两级表目录检索判定已建模表未覆盖核心业务词，转入未建模物理表冷启动"],
                    core_terms=core_terms,
                    gated_out_candidates=stage1_res.gated_out_modeled,
                    unmodeled_matches=stage1_res.unmodeled_matches,
                )
            elif (
                not bypass
                and stage1_res.catalog_available
                and stage1_res.preferred_route
                in (
                    "unmodeled_cold_start",
                    "clarify_scope",
                )
            ):
                modeled = [
                    c for c in stage1_res.candidates if c.get("is_modeled") and c.get("dataset_id")
                ]
                clar_opts = [
                    ClarificationOption(
                        label=f"{index} · {c['display_name']}",
                        value=str(c["dataset_id"]),
                        anchored_table=str(c["dataset_id"]),
                        datasource_id=str(c["datasource_id"]),
                    )
                    for index, c in enumerate(modeled[:4], 1)
                ]
                selection = TableSelectionDecision(
                    branch="clarification_scope",
                    selected_bundle=None,
                    filtered_out_summary=dict(ds_filter_stats or {}),
                    clarification=ClarificationEvent(
                        question="已建模数据集未覆盖核心业务实体，请确认要查询的范围。",
                        options=clar_opts,
                    ),
                    clarification_reason="表目录两级门控阻止误选",
                    notes=["已通过核心业务词覆盖门控阻止误选无关已建模表"],
                    core_terms=core_terms,
                    gated_out_candidates=stage1_res.gated_out_modeled,
                    unmodeled_matches=stage1_res.unmodeled_matches,
                )
            else:
                selection = await select_candidate_table(
                    self._session,
                    question=rewritten_question,
                    hits=hits,
                    open_entity_dataset_ids=open_entity_ds_ids,
                    user_ctx=user_ctx,
                    domain_obj=domain_obj,
                    datasource_id=datasource_id,
                    allowed_datasource_ids=allowed_ds_ids,
                    anchored_table=anchored_table,
                    dataset_ref=dataset_ref,
                    default_dataset_id=dataset_id,
                    dataset_id_is_session=dataset_id_is_session,
                    allow_unique_default=bool(
                        track_hint
                        or (history and not datasource_id)
                        or (domain_obj and domain_obj.no_egress)
                    ),
                    clarification_selected=clarification_selected,
                    ds_filter_stats=ds_filter_stats,
                    llm_assist_enabled=bool(
                        not scope_no_egress
                        and selector_enabled
                        and self._llm is not None
                        and self._llm_configured
                    ),
                    llm_assist_margin=selector_margin,
                    llm_assist_min_score=selector_min_score,
                    llm_assist_max_candidates=selector_max_cands,
                    llm_assist_min_confidence=selector_min_conf,
                    llm_selector_callback=_llm_select_callback
                    if (selector_enabled and self._llm is not None and self._llm_configured)
                    else None,
                    reliable_vector_threshold=eff_reliable_vec,
                    core_terms=core_terms,
                    conflict_margin=self._settings.table_arbitration_conflict_margin
                    if self._settings
                    else 0.10,
                    catalog_rows=stage1_res.scoped_rows if stage1_res.catalog_available else None,
                    catalog_entries_by_ds_id=stage1_res.entries_by_dataset_id or None,
                    catalog_corpora_by_ds_id=stage1_res.safe_corpora_by_dataset_id
                    if stage1_res.catalog_available
                    else None,
                    catalog_allowed_columns_by_ds_id=stage1_res.safe_allowed_columns_by_dataset_id
                    if stage1_res.catalog_available
                    else None,
                    catalog_denied_columns_by_ds_id=stage1_res.safe_denied_columns_by_dataset_id
                    if stage1_res.catalog_available
                    else None,
                    catalog_inventory_complete_by_ds_id=(
                        stage1_res.inventory_complete_by_dataset_id
                        if stage1_res.catalog_available
                        else None
                    ),
                    catalog_unmodeled_matches=stage1_res.unmodeled_matches or None,
                    allow_unmodeled_fallback=allow_unmodeled_fallback,
                )
            arbitration = selection.arbitration
            fallback = bool(arbitration and arbitration.modeled_fallback)
            bypass_summary = [
                {
                    "type": h.entity_type,
                    "dataset_id": str(h.dataset_id),
                    "match_reason": h.metadata["match_reason"],
                    "score": h.score,
                }
                for h in bypass[:8]
            ]
            if stage1_res.catalog_available or bypass or arbitration:
                search_resp.two_stage_retrieval = {
                    **stage1_res.to_trace_dict(),
                    "strong_bypass": bypass_summary,
                    **(arbitration.trace() if arbitration else {}),
                }
            bundle = selection.selected_bundle
            s2_dur = max(1, _offset() - s2_start)

            per_type_counts = {
                "dataset": len(dataset_hits),
                "metric": len(metric_hits),
                "dimension": len(dim_hits),
                "business_rule": len(rule_hits),
                "golden_sql": len(golden_hits),
            }
            visible_tables = list(
                dict.fromkeys(
                    [
                        *(c.code for c in selection.candidates[:8]),
                        *(
                            [bundle.dataset.code]
                            if bundle is not None and bundle.dataset.code
                            else []
                        ),
                    ]
                )
            )
            combined_filter_stats = dict(selection.filtered_out_summary)
            for fk, fv in (search_resp.filter_stats or {}).items():
                combined_filter_stats.setdefault(fk, fv)
            channels_payload = [c.model_dump(mode="json") for c in search_resp.channels]
            matches_payload = [
                {
                    "type": h.entity_type,
                    "code": h.code,
                    "name": "[敏感维度]"
                    if (h.entity_type == "dimension" and h.metadata.get("is_sensitive"))
                    else h.name,
                    "score": h.score,
                    "match_source": h.match_source,
                    "match_reason": h.metadata.get("match_reason"),
                    "channel_scores": h.metadata.get("channel_scores"),
                    "channel_ranks": h.metadata.get("channel_ranks"),
                    "rrf_score": h.metadata.get("rrf_score"),
                    "rrf_norm": h.metadata.get("rrf_norm"),
                    "fused_base": h.metadata.get("fused_base"),
                    "weak_vector_only": h.metadata.get("weak_vector_only"),
                    "rrf_contributions": h.metadata.get("rrf_contributions"),
                    "rerank_delta": h.metadata.get("rerank_delta"),
                    "rerank_reasons": h.metadata.get("rerank_reasons"),
                }
                for h in hits[:16]
            ]
            degrade_suffix = (
                f" · degrade={search_resp.degradation_reason}"
                if search_resp.degradation_reason
                else ""
            )
            ret_step = await self._add_step(
                trace.id,
                parent_step_id=root_step.id,
                span_kind="RETRIEVER",
                name="混合语义检索（三路召回与 RRF 融合）",
                stage="retrieve",
                status="ok",
                start_offset_ms=s2_start,
                duration_ms=s2_dur,
                summary=(
                    f"backend={search_resp.backend} · vec={search_resp.vector_status}"
                    f"{degrade_suffix} · hits={len(hits)} "
                    f"(T={len(dataset_hits)}, M={len(metric_hits)}, D={len(dim_hits)}, "
                    f"R={len(rule_hits)}, G={len(golden_hits)})"
                ),
                input_payload={
                    "query_length": len(rewritten_question),
                    "domain_id": str(domain_obj.id) if domain_obj else None,
                    "datasource_id": str(datasource_id) if datasource_id else None,
                    "per_type_limits": dict(per_type_limits),
                    "open_entity_candidate_count": len(open_entity_ds_ids),
                    "query_no_egress": scope_no_egress,
                }
                if include_dev
                else None,
                output_payload={
                    "backend": search_resp.backend,
                    "vector_status": search_resp.vector_status,
                    "degradation_reason": search_resp.degradation_reason,
                    "degradation_message": search_resp.degradation_message,
                    "vector_profile": search_resp.vector_profile,
                    "channels": channels_payload,
                    "fusion_summary": search_resp.fusion_summary,
                    "two_stage_retrieval": search_resp.two_stage_retrieval,
                    "per_type_counts": per_type_counts,
                    "visible_tables": visible_tables,
                    "filtered_out_summary": combined_filter_stats,
                    "matches": matches_payload,
                }
                if include_dev
                else None,
                attributes={
                    "backend": search_resp.backend,
                    "vector_status": search_resp.vector_status,
                    "degradation_reason": search_resp.degradation_reason,
                    "total_hits": len(hits),
                    "per_type_counts": per_type_counts,
                    "candidate_count": len(selection.candidates),
                },
            )
            yield _step_event(
                step_id=ret_step.id,
                num=step_num,
                span_kind="RETRIEVER",
                name="权限裁剪与混合检索",
                category="retrieval",
                start_ms=s2_start,
                dur_ms=s2_dur,
                status="ok",
                summary=(
                    f"命中 {len(hits)} 条授权语义资产（vec={search_resp.vector_status}"
                    f"{degrade_suffix}）"
                    if include_dev
                    else "已完成授权语义口径检索与范围裁剪。"
                ),
                include_dev=include_dev,
            )

            # Nested per-channel retrieval child spans + RRF fusion span
            ch_offset = s2_start + int(search_resp.fusion_summary.get("prep_latency_ms") or 0)
            ch_labels = {
                "keyword": "关键词召回通道",
                "fuzzy": "模糊文本召回通道",
                "vector": "向量语义召回通道",
            }
            for ch in search_resp.channels:
                step_num += 1
                ch_dict = ch.model_dump(mode="json")
                ch_span_status = "error" if ch.status == "error" else "ok"
                ch_summary = (
                    f"engine={ch.engine} · status={ch.status} · hits={ch.hit_count} · "
                    f"{ch.latency_ms}ms" + (f" · {ch.error_code}" if ch.error_code else "")
                )
                await self._add_step(
                    trace.id,
                    parent_step_id=ret_step.id,
                    span_kind="RETRIEVER",
                    name=ch_labels.get(ch.channel, f"{ch.channel} 召回"),
                    stage="retrieve_channel",
                    status=ch_span_status,
                    start_offset_ms=ch_offset,
                    duration_ms=max(1, ch.latency_ms),
                    summary=ch_summary,
                    error_code=ch.error_code if ch.status == "error" else None,
                    error_message=ch.reason if ch.status == "error" else None,
                    input_payload={
                        "channel": ch.channel,
                        "engine": ch.engine,
                        "invoked": ch.invoked,
                        "model_name": ch.model_name,
                        "model_version": ch.model_version,
                        "dimension": ch.dimension,
                    }
                    if include_dev
                    else None,
                    output_payload=ch_dict if include_dev else None,
                    attributes={
                        "channel": ch.channel,
                        "engine": ch.engine,
                        "invoked": ch.invoked,
                        "channel_status": ch.status,
                        "hit_count": ch.hit_count,
                        "degradation_reason": ch.error_code,
                    },
                )
                ch_offset += ch.latency_ms

            step_num += 1
            fs_sum = search_resp.fusion_summary
            fusion_step = await self._add_step(
                trace.id,
                parent_step_id=ret_step.id,
                span_kind="CHAIN",
                name="RRF 去重融合与业务重排",
                stage="retrieve_fusion",
                status="ok",
                start_offset_ms=ch_offset,
                duration_ms=max(1, int(fs_sum.get("fusion_latency_ms") or 0)),
                summary=(
                    f"method=rrf(k={fs_sum.get('rrf_k', 60)}) · "
                    f"dedup={fs_sum.get('pre_dedup', 0)}->{fs_sum.get('post_dedup', 0)} · "
                    f"reranked={fs_sum.get('reranked_count', 0)}"
                ),
                input_payload={
                    "active_channels": fs_sum.get("active_channels", []),
                    "weights": fs_sum.get("weights", {}),
                    "channel_floors": fs_sum.get("channel_floors", {}),
                }
                if include_dev
                else None,
                output_payload={
                    "fusion_summary": fs_sum,
                    "two_stage_retrieval": search_resp.two_stage_retrieval,
                    "matches": matches_payload,
                }
                if include_dev
                else None,
                attributes={
                    "method": "rrf",
                    "rrf_k": fs_sum.get("rrf_k", 60),
                    "pre_dedup": fs_sum.get("pre_dedup", 0),
                    "post_dedup": fs_sum.get("post_dedup", 0),
                    "reranked_count": fs_sum.get("reranked_count", 0),
                },
            )

            # Nested table selection decision & candidate breakdown span
            step_num += 1
            sel_trace = selection.to_trace_dict()
            if search_resp.two_stage_retrieval:
                sel_trace.update(
                    strong_bypass=bypass_summary,
                    catalog_available=stage1_res.catalog_available,
                    preferred_route=stage1_res.preferred_route,
                    stage1_candidates=stage1_res.candidates[:10],
                )
            sel_step = await self._add_step(
                trace.id,
                parent_step_id=ret_step.id,
                span_kind="CHAIN",
                name="多候选综合评分与选表决策",
                stage="table_selection",
                status="ok",
                start_offset_ms=s2_start,
                duration_ms=max(1, s2_dur),
                summary=(
                    f"branch={selection.branch} · "
                    f"selected={bundle.dataset.code if bundle else 'none'} · "
                    f"candidates={len(selection.candidates)}"
                    + (" · llm_assist=triggered" if selection.llm_assist.triggered else "")
                ),
                input_payload={
                    "has_anchored_table": bool(anchored_table),
                    "has_dataset_ref": bool(dataset_ref),
                    "has_dataset_id": dataset_id is not None,
                    "dataset_id_is_session": dataset_id_is_session,
                    "signals": selection.signals.to_dict(),
                    "weights": dict(selection.weights),
                }
                if include_dev
                else None,
                output_payload=sel_trace if include_dev else None,
                attributes={
                    "branch": selection.branch,
                    "candidate_count": len(selection.candidates),
                    "clarification_reason": selection.clarification_reason,
                    "llm_assist_triggered": selection.llm_assist.triggered,
                    "llm_assist_skipped_reason": selection.llm_assist.skipped_reason,
                },
            )
            if fallback:
                fallback_steps.extend([ret_step, fusion_step, sel_step])
            for sel_gw, sel_t0 in selector_llm_records:
                await self._enrich_llm_step(
                    sel_gw, start_offset_ms=sel_t0, parent_step_id=sel_step.id
                )
            yield _step_event(
                step_id=sel_step.id,
                num=step_num,
                span_kind="CHAIN",
                name="候选评分与选表",
                category="retrieval",
                start_ms=s2_start,
                dur_ms=max(1, s2_dur),
                status="ok",
                summary=(
                    f"分支 {selection.branch}，候选 {len(selection.candidates)} 张"
                    if include_dev
                    else "已完成目标数据范围筛选。"
                ),
                include_dev=include_dev,
            )

            # --------------------------------------------------------------
            # Ambiguity Clarification Gate & Cold-Start Fallback
            # --------------------------------------------------------------
            resolution = Resolution()
            literals = local_literals(bundle.dimensions, question) if bundle else {}
            if bundle:
                ent_start = _offset()
                resolution = await resolve_entities(
                    self._session, bundle, question, history or [], bindings or []
                )
                for choice in resolution.choices:
                    if choice.dim.value_mode == "open_entity":
                        pattern = re.escape(choice.term).replace(r"\ ", r"\s+")
                        match = re.search(pattern, question, re.I)
                        if match and match[0] not in literals.values():
                            literals[f"__LOCAL_{len(literals)}__"] = match[0]
                if resolution.choices or resolution.notes or resolution.card is not None:
                    step_num += 1
                    await self._add_step(
                        trace.id,
                        parent_step_id=ret_step.id,
                        span_kind="CHAIN",
                        name="本地实体消歧与预处理",
                        stage="entity_resolve",
                        status="ok",
                        start_offset_ms=ent_start,
                        duration_ms=max(1, _offset() - ent_start),
                        summary=(
                            f"choices={len(resolution.choices)} · "
                            f"masked_literals={len(literals)} · "
                            f"needs_clarify={resolution.card is not None}"
                        ),
                        input_payload={
                            "dataset": bundle.dataset.code,
                            "bindings_count": len(bindings or []),
                            "history_turns": len(history or []),
                        }
                        if include_dev
                        else None,
                        output_payload={
                            "choice_dimensions": [c.dim.code for c in resolution.choices],
                            "masked_literal_count": len(literals),
                            "needs_clarification": resolution.card is not None,
                            "notes_count": len(resolution.notes),
                        }
                        if include_dev
                        else None,
                        attributes={"masked_literal_count": len(literals)},
                    )
            trace.question = mask_literals(question, literals)
            if include_dev and isinstance(ret_step.input_payload_json, dict):
                ret_step.input_payload_json = {
                    **ret_step.input_payload_json,
                    "query_masked": trace.question[:500],
                }
            clarification = selection.clarification
            schema = None
            if fallback and bundle:
                bundle = await resolve_dataset_bundle(
                    self._session,
                    user_ctx=user_ctx,
                    dataset_id=bundle.dataset.id,
                    require_datasource_ready=True,
                )
                schema = await modeled_schema(
                    self._session,
                    bundle,
                    user_ctx,
                    bundle.catalog_entry,
                )
                if (
                    not schema.allowed
                    or not schema.safe(question)
                    or scope_no_egress
                    or bundle.no_egress
                    or not bundle.dataset.allow_track2_sql
                    or track_hint == "track1_spec"
                    or not self._llm_configured
                    or self._llm is None
                    or literals
                    or resolution.choices
                ):
                    clarification = ClarificationEvent(
                        question="已定位到授权数据集，但当前权限或运行模式不支持依据字段生成查询。请补充已建模指标或调整查询范围。",
                    )
            if (
                bundle
                and not clarification
                and (bundle.no_egress or scope_no_egress)
                and not bundle.metrics
                and not bundle.dimensions
            ):
                clarification = ClarificationEvent(
                    question="当前数据集禁止出网，且没有可供本地查询的指标或维度，请调整查询范围。"
                )
            if bundle is None and clarification is None:
                if track_hint == "track1_spec":
                    raise BadRequestError("未匹配已建模数据集。", code="DATASET_NOT_FOUND")
                cold_start_t0 = _offset()
                preferred_refs = (
                    {str(m["table_ref"]) for m in selection.unmodeled_matches if m.get("table_ref")}
                    if selection.unmodeled_matches
                    else None
                )
                cold_result = await resolve_cold_start(
                    self._session,
                    datasource_id=datasource_id,
                    domain=domain_obj,
                    user_ctx=user_ctx,
                    question=rewritten_question,
                    anchored_table=anchored_table,
                    connector_resolver=self._connector_resolver,
                    preferred_table_refs=preferred_refs,
                )
                step_num += 1
                await self._add_step(
                    trace.id,
                    parent_step_id=ret_step.id,
                    span_kind="CHAIN",
                    name="冷启动物理表解析",
                    stage="cold_start",
                    status="ok",
                    start_offset_ms=cold_start_t0,
                    duration_ms=max(1, _offset() - cold_start_t0),
                    summary=(
                        "冷启动返回候选澄清"
                        if isinstance(cold_result, ClarificationEvent)
                        else f"冷启动选定未建模表 {cold_result.dataset.source_table}"
                    ),
                    input_payload={
                        "datasource_id": str(datasource_id) if datasource_id else None,
                        "anchored_table": anchored_table,
                    }
                    if include_dev
                    else None,
                    output_payload={
                        "outcome": (
                            "clarification"
                            if isinstance(cold_result, ClarificationEvent)
                            else "selected"
                        ),
                        "selected_table": (
                            None
                            if isinstance(cold_result, ClarificationEvent)
                            else cold_result.dataset.source_table
                        ),
                        "option_count": (
                            len(cold_result.options)
                            if isinstance(cold_result, ClarificationEvent)
                            else 0
                        ),
                    }
                    if include_dev
                    else None,
                )
                if isinstance(cold_result, ClarificationEvent):
                    clarification = cold_result
                else:
                    bundle = cold_result
            elif clarification is None and fallback:
                clarification = resolution.card
            elif clarification is None:
                clarification = resolution.card or _detect_clarification(
                    question=rewritten_question,
                    hits=hits,
                    bundle=bundle,
                    has_explicit_clarification_choice=clarification_selected,
                )
            if clarification is not None:
                trace.execution_status = "clarification_required"
                trace.guard_status = "skipped"
                trace.duration_ms = _offset()
                _finalize_root(
                    "ok",
                    summary="触发澄清卡片等待用户确认",
                    output_payload={
                        "status": "clarification_required",
                        "selection_branch": selection.branch,
                        "option_count": len(clarification.options),
                    },
                )
                final_meta["status"] = "clarification_required"
                final_meta["clarification"] = clarification.model_dump(mode="json")
                await self._session.commit()
                if on_complete is not None:
                    await on_complete(final_meta)
                yield clarification
                yield DoneEvent(query_trace_id=trace_id_str, status="clarification_required")
                return

            if bundle is None:
                raise BadRequestError("未找到授权数据集。", code="DATASET_NOT_FOUND")
            if not bundle.unmodeled and not fallback:
                bundle = await resolve_dataset_bundle(
                    self._session,
                    user_ctx=user_ctx,
                    dataset_id=bundle.dataset.id,
                    require_datasource_ready=True,
                )
            if (
                scope_no_egress
                or (domain_obj and domain_obj.no_egress)
                or any(
                    m.no_egress
                    and any(
                        term and term.casefold() in question.casefold()
                        for term in (m.code, m.name, *(m.synonyms_json or []))
                    )
                    for m in bundle.metrics
                )
            ):
                bundle.no_egress = True
            if selected_metric:
                refreshed_visible = {
                    n.casefold()
                    for n in permitted_columns(
                        bundle.dataset, (grants or {}).get(bundle.dataset.id, set())
                    )
                }
                refreshed_sensitive: set[str] = set()
                for dim in bundle.dimensions:
                    if dim.is_sensitive or dim.no_egress:
                        extracted = extract_column_names(dim.column_expr)
                        if extracted is None:
                            refreshed_sensitive.update(field_names(bundle.dataset))
                            refreshed_visible.clear()
                        else:
                            refreshed_sensitive.update(extracted)
                            refreshed_visible -= extracted
                refreshed_phys, _ = physical_inventory(bundle.catalog_entry)
                refreshed_cls_restricted = {
                    rule.column_name.casefold()
                    for rule in bundle.cls_rules
                    if rule.action != "allow"
                }
                refreshed_denied = (
                    refreshed_phys
                    | field_names(bundle.dataset)
                    | refreshed_cls_restricted
                    | refreshed_sensitive
                ) - refreshed_visible
                refreshed_denied |= refreshed_sensitive | refreshed_cls_restricted
                refreshed_metric = next(
                    (
                        m
                        for m in bundle.metrics
                        if m.id == selected_metric.id
                        and m.dataset_id == bundle.dataset.id
                        and m.is_active
                        and m.status == "certified"
                    ),
                    None,
                )
                if (
                    refreshed_metric is None
                    or bundle.dataset.datasource_id not in allowed_ds_ids
                    or not usable_metric(
                        refreshed_metric,
                        refreshed_visible,
                        denied=refreshed_denied,
                        dialect=bundle.dialect,
                    )
                ):
                    raise ForbiddenError("所选指标不可用，请重新选择。", code="METRIC_UNAVAILABLE")
                selected_metric = refreshed_metric
                if selected_metric.no_egress:
                    bundle.no_egress = True
                bundle.metrics = [selected_metric]
                bundle.golden_sqls = []
            trace.dataset_id = bundle.dataset.id
            trace.datasource_id = bundle.datasource.id
            trace.dialect = bundle.dialect
            track = (
                "track1_spec"
                if resolution.choices or selected_metric
                else _initial_track(bundle, track_hint)
            )
            if fallback:
                if bundle.no_egress or not bundle.dataset.allow_track2_sql:
                    raise ForbiddenError("数据集不允许受控 SQL 生成", code="TRACK2_DISABLED")
                track = "track2_sql"
            trace.track = track
            if bundle.unmodeled:
                trace.caliber_badge = "unmodeled_sql"
                yield await route_step("NO_SEMANTIC_DATASET", cold=True)
                if not self._llm_configured or not self._llm:
                    raise ServiceUnavailableError(
                        "裸库问数需要可用的模型。", code="LLM_NOT_CONFIGURED"
                    )

            dlp_level: DlpLevel = (
                bundle.egress_dlp_level  # type: ignore[assignment]
                if bundle.egress_dlp_level in ("L1", "L2", "L3")
                else "L1"
            )
            restricted = {
                rule.column_name.casefold() for rule in bundle.cls_rules if rule.action != "allow"
            }
            physical, inventory_complete = physical_inventory(bundle.catalog_entry)
            if not bundle.unmodeled:
                if grants is not None:
                    allowed_names = {
                        n.casefold()
                        for n in permitted_columns(
                            bundle.dataset, grants.get(bundle.dataset.id, set())
                        )
                    }
                    restricted.update((physical | field_names(bundle.dataset)) - allowed_names)
                else:
                    restricted.update(physical - field_names(bundle.dataset))
            for dim in bundle.dimensions:
                if dim.no_egress or dim.is_sensitive:
                    restricted.update(
                        extract_column_names(dim.column_expr) or field_names(bundle.dataset)
                    )
            if schema:
                restricted.update(schema.restricted)
            rewritten_question = trace.question.strip()
            if history:
                history = [
                    {
                        **m,
                        "content": mask_literals(
                            m["content"], local_literals(bundle.dimensions, m["content"])
                        ),
                    }
                    for m in history
                ]

            # STAGE 2: Coreference Rewrite (rewrite)
            # --------------------------------------------------------------
            yield StageEvent(stage="rewrite", message="意图识别与多轮指代改写")
            step_num += 1
            s1_start = _offset()
            used_rewrite_llm = False
            if (
                history
                and not fallback
                and not selected_metric
                and self._llm is not None
                and self._llm_configured
                and not bundle.no_egress
                and not bundle.unmodeled
                and not literals
                and not resolution.choices
            ):
                try:
                    rw_msgs = build_rewrite_messages(
                        question=rewritten_question,
                        history=history,
                        domain_name=bundle.domain.name,
                    )
                    rw_out, rw_gw = await call_llm(
                        response_model=RewriteOutput,
                        messages=rw_msgs,
                        dlp_level=dlp_level,
                        domain_id=bundle.domain.id,
                        dataset_id=bundle.dataset.id,
                        user_id=user_ctx.user_id,
                        query_trace_id=trace.id,
                        stage="rewrite",
                        step_name="指代改写与意图归一化（LLM）",
                        request_id=req_id,
                    )
                    rewritten_question = rw_out.rewritten_question.strip() or rewritten_question
                    rw_step = await self._enrich_llm_step(
                        rw_gw, start_offset_ms=s1_start, parent_step_id=root_step.id
                    )
                    used_rewrite_llm = True
                    yield _step_event(
                        step_id=rw_step.id if rw_step else uuid.uuid4(),
                        num=step_num,
                        span_kind="LLM",
                        name="指代改写与意图归一化",
                        category="llm",
                        start_ms=s1_start,
                        dur_ms=rw_gw.response.latency_ms,
                        status="ok",
                        summary=(
                            f"改写为：{rewritten_question[:80]}"
                            if include_dev
                            else "已完成问题意图理解与上下文准备。"
                        ),
                        include_dev=include_dev,
                    )
                except (EgressBlockedError, LLMProviderError):
                    # Fall back gracefully to original question if rewrite blocked/unavailable
                    pass

            if not used_rewrite_llm:
                s1_dur = max(1, _offset() - s1_start)
                rw_local = await self._add_step(
                    trace.id,
                    parent_step_id=root_step.id,
                    span_kind="CHAIN",
                    name="问题意图预处理（本地规则）",
                    stage="rewrite",
                    status="ok",
                    start_offset_ms=s1_start,
                    duration_ms=s1_dur,
                    summary="无指代上下文或离线模式，保留原始提问",
                    input_payload={"question": rewritten_question} if include_dev else None,
                    output_payload={"rewritten_question": rewritten_question}
                    if include_dev
                    else None,
                )
                yield _step_event(
                    step_id=rw_local.id,
                    num=step_num,
                    span_kind="CHAIN",
                    name="问题意图预处理",
                    category="prep",
                    start_ms=s1_start,
                    dur_ms=s1_dur,
                    status="ok",
                    summary="已完成问题意图理解与上下文准备。",
                    include_dev=include_dev,
                )

            # --------------------------------------------------------------
            # STAGE 3: Plan & Generate (Track 1 Spec / Track 2 SQL)
            # --------------------------------------------------------------
            yield StageEvent(
                stage="plan",
                message=(
                    "Track 1 语义口径规划与确定性编译"
                    if track == "track1_spec"
                    else "Track 2 受控 SQL 生成"
                ),
            )
            step_num += 1
            s3_start = _offset()
            compiled = None
            compiled_spec: SemanticQuerySpec | None = None
            raw_sql = ""
            explanation = ""
            resolved_metric_names: list[str] = []
            resolved_metric_cols: list[str] = []
            resolved_dim_cols: list[str] = []
            can_use_llm = (
                self._llm is not None
                and self._llm_configured
                and not bundle.no_egress
                and not scope_no_egress
            )

            fallback_reason = None
            private_sql = False
            plan_step: QueryTraceStep | None = None
            resolution_dim_codes = {c.dim.code for c in resolution.choices}
            if track == "track1_spec" or not can_use_llm:
                t1_ctx = build_planner_context(
                    inventory_complete=inventory_complete,
                    mode="track1",
                    question=rewritten_question,
                    dataset=bundle.dataset,
                    metrics=bundle.metrics,
                    dimensions=bundle.dimensions,
                    rules=bundle.business_rules,
                    golden_sqls=bundle.golden_sqls,
                    restricted_columns=restricted,
                    metric_hits=metric_hits,
                    dim_hits=dim_hits,
                    rule_hits=rule_hits,
                    golden_hits=golden_hits,
                    resolution_dim_codes=resolution_dim_codes,
                    dialect=bundle.dialect,
                )
                ctx_step_t0 = _offset()
                step_num += 1
                ctx_counts = t1_ctx.summary_counts
                ctx_summary = (
                    f"M={ctx_counts['metric']['included']}/{ctx_counts['metric']['before']} · "
                    f"D={ctx_counts['dimension']['included']}/"
                    f"{ctx_counts['dimension']['before']} · "
                    f"C={ctx_counts['column']['included']}/{ctx_counts['column']['before']} · "
                    f"G={ctx_counts['golden_sql']['included']}/"
                    f"{ctx_counts['golden_sql']['before']}"
                )
                ctx_step = await self._add_step(
                    trace.id,
                    parent_step_id=root_step.id,
                    span_kind="CHAIN",
                    name="规划上下文筛排与提示词组装（Track 1）",
                    stage="context_assembly",
                    status="ok",
                    start_offset_ms=ctx_step_t0,
                    duration_ms=max(1, _offset() - ctx_step_t0),
                    summary=ctx_summary,
                    input_payload=t1_ctx.to_trace_input(
                        question_len=len(rewritten_question),
                        no_egress=bundle.no_egress,
                        dlp_level=dlp_level,
                    )
                    if include_dev
                    else None,
                    output_payload=t1_ctx.to_trace_output() if include_dev else None,
                    attributes={"mode": "track1", "summary_counts": t1_ctx.summary_counts},
                )
                yield _step_event(
                    step_id=ctx_step.id,
                    num=step_num,
                    span_kind="CHAIN",
                    name="提示词上下文组装",
                    category="prep",
                    start_ms=ctx_step_t0,
                    dur_ms=ctx_step.duration_ms,
                    status="ok",
                    summary=(
                        "已完成规划上下文筛排与标准问答校验。"
                        if include_dev
                        else "已完成问题意图理解与上下文准备。"
                    ),
                    include_dev=include_dev,
                )
                step_num += 1
                s3_start = _offset()
                if can_use_llm and self._llm is not None:
                    msgs = build_track1_spec_messages(
                        question=rewritten_question,
                        dataset=bundle.dataset,
                        metrics=bundle.metrics,
                        dimensions=bundle.dimensions,
                        restricted_columns=restricted,
                        rules=bundle.business_rules,
                        golden_sqls=bundle.golden_sqls,
                        planner_context=t1_ctx,
                        dialect=bundle.dialect,
                        inventory_complete=inventory_complete,
                    )
                    try:
                        plan, gw_res = await call_llm(
                            response_model=Track1Plan,
                            messages=msgs,
                            dlp_level=dlp_level,
                            domain_id=bundle.domain.id,
                            dataset_id=bundle.dataset.id,
                            referenced_tables=[bundle.dataset.source_table],
                            metadata={"content_kind": "schema"},
                            user_id=user_ctx.user_id,
                            query_trace_id=trace.id,
                            stage="plan",
                            step_name="Track 1 SemanticQuerySpec 生成（LLM）",
                            request_id=req_id,
                        )

                    except LLMProviderError as exc:
                        if exc.code != "LLM_SCHEMA_VALIDATION_FAILED":
                            raise
                        fallback_reason = exc.code
                    else:
                        if isinstance(plan.root, Track2Required):
                            fallback_reason = redact_text(
                                plan.root.fallback_reason or "SPEC_UNSUPPORTED"
                            )
                        else:
                            compiled_spec = plan.root
                        plan_step = await self._enrich_llm_step(
                            gw_res, start_offset_ms=s3_start, parent_step_id=root_step.id
                        )
                        yield _step_event(
                            step_id=plan_step.id if plan_step else uuid.uuid4(),
                            num=step_num,
                            span_kind="LLM",
                            name="Track 1 语义规划",
                            category="llm",
                            start_ms=s3_start,
                            dur_ms=gw_res.response.latency_ms,
                            status="ok",
                            summary=(
                                "已评估语义规范表达能力。"
                                if include_dev
                                else "已完成语义查询规划（未发送明细行数据）。"
                            ),
                            include_dev=include_dev,
                        )
                else:
                    compiled_spec, unsupported_reasons = _build_local_spec_fallback(
                        rewritten_question if resolution.choices else question,
                        bundle,
                        metric_hits,
                        dim_hits,
                    )
                    if resolution.choices:
                        unsupported_reasons = [
                            r
                            for r in unsupported_reasons
                            if r != "维度值筛选"
                            or any(
                                word in question and all(c.term != word for c in resolution.choices)
                                for d in bundle.dimensions
                                for word in d.enum_values_json
                                if len(word) >= 2
                            )
                        ]
                        compiled_spec.dimensions = [
                            d.code
                            for d in bundle.dimensions
                            if "按" + d.name in question or "各" + d.name in question
                        ]
                    if unsupported_reasons:
                        reason_text = "、".join(unsupported_reasons)
                        m_code = compiled_spec.metrics[0] if compiled_spec.metrics else "指标"
                        m_val = compiled_spec.metrics[0] if compiled_spec.metrics else ""
                        clar_evt = ClarificationEvent(
                            question=(
                                f"当前处于离线/防出网本地模式，无法完整解析以下条件：{reason_text}。"
                                "为避免结果失真，请确认后续操作："
                            ),
                            options=[
                                ClarificationOption(
                                    label=f"仅查看全口径 {m_code} 汇总（无额外筛选）",
                                    value=f"查询 {m_val} 汇总".strip(),
                                ),
                                ClarificationOption(
                                    label="使用免 LLM 重算接口指定精确筛选条件",
                                    value="请通过筛选器指定精确过滤条件与时间范围后重算",
                                ),
                            ],
                        )
                        trace.execution_status = "clarification_required"
                        trace.guard_status = "skipped"
                        trace.duration_ms = _offset()
                        final_meta["status"] = "clarification_required"
                        final_meta["clarification"] = clar_evt.model_dump(mode="json")
                        await self._add_step(
                            trace.id,
                            parent_step_id=root_step.id,
                            span_kind="CHAIN",
                            name="本地规则回退拦截未解析条件",
                            stage="plan",
                            status="ok",
                            start_offset_ms=s3_start,
                            duration_ms=max(1, _offset() - s3_start),
                            summary=f"未静默丢弃条件：{reason_text}",
                            attributes={"unsupported_reasons": unsupported_reasons},
                        )
                        _finalize_root("ok", summary="本地模式拦截未解析条件并触发澄清")
                        await self._session.commit()
                        if on_complete is not None:
                            await on_complete(final_meta)
                        yield clar_evt
                        yield DoneEvent(
                            query_trace_id=trace_id_str, status="clarification_required"
                        )
                        return
                    s3_dur = max(1, _offset() - s3_start)
                    local_plan_step = await self._add_step(
                        trace.id,
                        parent_step_id=root_step.id,
                        span_kind="CHAIN",
                        name="Track 1 本地规则规划（0 次 LLM）",
                        stage="plan",
                        status="ok",
                        start_offset_ms=s3_start,
                        duration_ms=s3_dur,
                        summary=(
                            "no_egress 策略启用本地规划"
                            if bundle.no_egress
                            else "离线规则生成 SemanticQuerySpec"
                        ),
                        output_payload=compiled_spec.model_dump(mode="json")
                        if include_dev
                        else None,
                        output_format="json",
                        attributes={"local_fallback": True, "no_egress": bundle.no_egress},
                    )
                    yield _step_event(
                        step_id=local_plan_step.id,
                        num=step_num,
                        span_kind="CHAIN",
                        name="语义规划（本地模式）",
                        category="prep",
                        start_ms=s3_start,
                        dur_ms=s3_dur,
                        status="ok",
                        summary="已完成本地语义查询规划（0 字节出网）。",
                        include_dev=include_dev,
                    )

                if compiled_spec is not None:
                    if selected_metric:
                        compiled_spec.metrics = [selected_metric.code]
                    resolution.apply(compiled_spec, literals)
                    entity_card = await align_planned(
                        self._session, bundle, compiled_spec, resolution, bindings or []
                    )
                    if entity_card:
                        trace.execution_status = "clarification_required"
                        trace.guard_status = "skipped"
                        trace.duration_ms = _offset()
                        final_meta.update(
                            status="clarification_required",
                            clarification=entity_card.model_dump(mode="json"),
                        )
                        await self._session.commit()
                        if on_complete is not None:
                            await on_complete(final_meta)
                        yield entity_card
                        yield DoneEvent(
                            query_trace_id=trace_id_str, status="clarification_required"
                        )
                        return
                    if literals and not compiled_spec.filters:
                        raise BadRequestError(
                            "未确认受保护值的筛选条件。", code="LOCAL_VALUES_REQUIRED"
                        )
                    if compiled_spec.filters:
                        step_num += 1
                        original_plan = compiled_spec
                        link_start = _offset()
                        compiled_spec, changes, private_sql = await link_filter_values(
                            self._session, compiled_spec, bundle.dimensions, literals
                        )
                        if private_sql and can_use_llm and plan_step:
                            # Do not retain sensitive literals from the planner in trace output.
                            plan_step.output_payload_json = original_plan.model_dump(
                                exclude={"filters"}, mode="json"
                            )
                        link_step = await self._add_step(
                            trace.id,
                            parent_step_id=root_step.id,
                            span_kind="CHAIN",
                            name="本地筛选值对齐",
                            stage="value_linking",
                            status="ok",
                            start_offset_ms=link_start,
                            duration_ms=max(1, _offset() - link_start),
                            summary="仅在本地按维度字典对齐筛选值。",
                            input_payload={"filter_count": len(compiled_spec.filters)}
                            if include_dev
                            else None,
                            output_payload={
                                "aligned_count": changes,
                                "private_sql": private_sql,
                            }
                            if include_dev
                            else None,
                            attributes={
                                "filters": len(compiled_spec.filters),
                                "aligned": changes,
                            },
                        )
                        yield _step_event(
                            step_id=link_step.id,
                            num=step_num,
                            span_kind="CHAIN",
                            name=link_step.name,
                            category="prep",
                            start_ms=link_start,
                            dur_ms=link_step.duration_ms,
                            status="ok",
                            summary="已在本地匹配筛选值。",
                            include_dev=include_dev,
                        )
                    comp_start = _offset()
                    try:
                        compiled = compile_semantic_spec(
                            compiled_spec,
                            dataset=bundle.dataset,
                            metrics=bundle.metrics,
                            dimensions=bundle.dimensions,
                            business_rules=bundle.business_rules,
                            dialect=bundle.dialect,
                        )
                    except SpecCompileError as exc:
                        if exc.code not in {
                            "SPEC_UNKNOWN_FIELD",
                            "SPEC_UNKNOWN_METRIC",
                            "SPEC_INVALID_TIME_RANGE",
                            "SPEC_INVALID_FILTER",
                            "SPEC_EMPTY_SELECT",
                        }:
                            raise
                        fallback_reason = exc.code
                    else:
                        step_num += 1
                        raw_sql = compiled.sql
                        resolved_metric_names = compiled.resolved_metric_names
                        resolved_metric_cols = compiled.resolved_metrics
                        resolved_dim_cols = compiled.resolved_dimensions
                        names = ", ".join(resolved_metric_names)
                        explanation = (
                            f"已按认证语义口径编译（指标：{names}）"
                            if track == "track1_spec"
                            else _safe_business_interpretation(track)
                        )
                        trace.spec_json = (
                            None if private_sql else compiled_spec.model_dump(mode="json")
                        )
                        comp_dur = max(1, _offset() - comp_start)
                        comp_step = await self._add_step(
                            trace.id,
                            parent_step_id=root_step.id,
                            span_kind="CHAIN",
                            name="SemanticQuerySpec 确定性编译 SQL",
                            stage="compile",
                            status="ok",
                            start_offset_ms=comp_start,
                            duration_ms=comp_dur,
                            summary=f"编译目标方言 {bundle.dialect}",
                            after_sql=None if private_sql else raw_sql,
                            input_payload={
                                "dataset": compiled_spec.dataset,
                                "metrics": list(compiled_spec.metrics),
                                "dimensions": list(compiled_spec.dimensions),
                                "filter_count": len(compiled_spec.filters),
                                "has_time_range": compiled_spec.time_range is not None,
                                "dialect": bundle.dialect,
                            }
                            if include_dev
                            else None,
                            output_payload={
                                "applied_rules": compiled.applied_rule_codes,
                                "resolved_metrics": compiled.resolved_metrics,
                                "resolved_dimensions": compiled.resolved_dimensions,
                                "private_sql": private_sql,
                            }
                            if include_dev
                            else None,
                            attributes={
                                "applied_rules": compiled.applied_rule_codes,
                                "private_sql": private_sql,
                            },
                        )
                        yield _step_event(
                            step_id=comp_step.id,
                            num=step_num,
                            span_kind="CHAIN",
                            name="确定性 SQL 编译",
                            category="prep",
                            start_ms=comp_start,
                            dur_ms=comp_dur,
                            status="ok",
                            summary="已按认证语义口径编译为只读 SQL。"
                            if include_dev
                            else "已完成口径编译。",
                            include_dev=include_dev,
                        )

            if fallback_reason:
                if not (
                    can_use_llm
                    and bundle.dataset.allow_track2_sql
                    and track_hint != "track1_spec"
                    and not private_sql
                    and not resolution.choices
                ):
                    raise BadRequestError(
                        "当前语义规范无法完整表达该问题。", code="SPEC_UNSUPPORTED"
                    )
                track = "track2_sql"
                trace.track = track
                compiled_spec = None
                yield await route_step(fallback_reason)
                step_num += 1
                s3_start = _offset()
                yield StageEvent(stage="plan", message="Track 2 受控 SQL 生成")

            if track != "track1_spec" and can_use_llm:
                if literals:
                    raise ForbiddenError(
                        "受保护的筛选值仅支持本地语义编译。", code="LOCAL_VALUES_REQUIRED"
                    )
                t2_ctx = build_planner_context(
                    inventory_complete=inventory_complete,
                    mode="track2",
                    question=rewritten_question,
                    dataset=bundle.dataset,
                    metrics=[] if fallback else bundle.metrics,
                    dimensions=[] if fallback else bundle.dimensions,
                    rules=[
                        r
                        for r in bundle.business_rules
                        if not schema or schema.safe(f"{r.title} {r.rule_text}")
                    ],
                    golden_sqls=[] if fallback else bundle.golden_sqls,
                    restricted_columns=restricted,
                    metric_hits=metric_hits,
                    dim_hits=dim_hits,
                    rule_hits=rule_hits,
                    golden_hits=golden_hits,
                    dialect=bundle.dialect,
                )
                if schema:
                    schema.prepare_context(t2_ctx)
                ctx_step_t0 = _offset()
                step_num += 1
                ctx_counts = t2_ctx.summary_counts
                ctx_summary = (
                    f"M={ctx_counts['metric']['included']}/{ctx_counts['metric']['before']} · "
                    f"D={ctx_counts['dimension']['included']}/"
                    f"{ctx_counts['dimension']['before']} · "
                    f"C={ctx_counts['column']['included']}/{ctx_counts['column']['before']} · "
                    f"G={ctx_counts['golden_sql']['included']}/"
                    f"{ctx_counts['golden_sql']['before']}"
                )
                ctx_step = await self._add_step(
                    trace.id,
                    parent_step_id=root_step.id,
                    span_kind="CHAIN",
                    name="规划上下文筛排与提示词组装（Track 2）",
                    stage="context_assembly",
                    status="ok",
                    start_offset_ms=ctx_step_t0,
                    duration_ms=max(1, _offset() - ctx_step_t0),
                    summary=ctx_summary,
                    input_payload=t2_ctx.to_trace_input(
                        question_len=len(rewritten_question),
                        no_egress=bundle.no_egress,
                        dlp_level=dlp_level,
                    )
                    if include_dev
                    else None,
                    output_payload=t2_ctx.to_trace_output() if include_dev else None,
                    attributes={"mode": "track2", "summary_counts": t2_ctx.summary_counts},
                )
                yield _step_event(
                    step_id=ctx_step.id,
                    num=step_num,
                    span_kind="CHAIN",
                    name="提示词上下文组装",
                    category="prep",
                    start_ms=ctx_step_t0,
                    dur_ms=ctx_step.duration_ms,
                    status="ok",
                    summary=(
                        "已完成 Track 2 上下文筛排与标准 SQL 安全校验。"
                        if include_dev
                        else "已完成问题意图理解与上下文准备。"
                    ),
                    include_dev=include_dev,
                )
                step_num += 1
                s3_start = _offset()
                msgs = build_track2_sql_messages(
                    table_comment=schema.comment if schema else "",
                    question=rewritten_question,
                    dataset=bundle.dataset,
                    dialect=bundle.dialect,
                    metrics=bundle.metrics,
                    dimensions=bundle.dimensions,
                    restricted_columns=restricted,
                    rules=bundle.business_rules,
                    golden_sqls=bundle.golden_sqls,
                    planner_context=t2_ctx,
                    inventory_complete=inventory_complete,
                )
                t2_out, gw_res = await call_llm(
                    response_model=Track2SQLOutput,
                    messages=msgs,
                    dlp_level=dlp_level,
                    domain_id=bundle.domain.id,
                    dataset_id=bundle.dataset.id,
                    referenced_tables=[bundle.dataset.source_table],
                    metadata={"content_kind": "schema"},
                    user_id=user_ctx.user_id,
                    query_trace_id=trace.id,
                    stage="plan",
                    step_name="Track 2 受控 SQL 生成（LLM）",
                    request_id=req_id,
                )
                raw_sql = t2_out.sql.strip()
                explanation = (
                    "已根据授权字段及业务规则生成受控查询。" if fallback else t2_out.explanation
                )
                plan_step = await self._enrich_llm_step(
                    gw_res, start_offset_ms=s3_start, parent_step_id=root_step.id
                )
                if fallback and plan_step:
                    # Never persist untrusted SQL or model prose in schema-fallback spans.
                    plan_step.output_payload_json = {
                        "modeled_fallback": False,
                        "modeled_fallback_status": "planned",
                    }
                    fallback_steps.append(plan_step)
                yield _step_event(
                    step_id=plan_step.id if plan_step else uuid.uuid4(),
                    num=step_num,
                    span_kind="LLM",
                    name="Track 2 受控 SQL 生成",
                    category="llm",
                    start_ms=s3_start,
                    dur_ms=gw_res.response.latency_ms,
                    status="ok",
                    summary=(
                        explanation if include_dev else "已完成语义查询规划（未发送明细行数据）。"
                    ),
                    include_dev=include_dev,
                )
            badge: CaliberBadge | None = (
                "unmodeled_sql"
                if bundle.unmodeled
                else "certified"
                if track == "track1_spec"
                else "metric_backed_exploratory"
                if track == "track2_sql"
                else None
            )
            trace.caliber_badge = badge
            final_meta["caliber_badge"] = badge

            async def route_repair() -> StepTraceEvent:
                nonlocal track, badge, compiled_spec, explanation
                track = "track2_sql"
                trace.track = track
                badge = "metric_backed_exploratory"
                trace.caliber_badge = badge
                final_meta["caliber_badge"] = badge
                trace.spec_json = None
                compiled_spec = None
                explanation = "编译结果经受控 SQL 修复。"
                return await route_step("SQL_REPAIR_REQUIRED")

            def trace_sql(sql: str) -> str:
                return "[已隐藏本地筛选条件]" if private_sql else sql

            trace.generated_sql = None if fallback else trace_sql(raw_sql)

            # --------------------------------------------------------------
            # STAGE 4 & 5: Mandatory QueryGuardrail + Controlled Self-Repair
            # --------------------------------------------------------------
            guard_cfg = bundle.build_guard_config(
                allowed_columns=schema.allowed if schema else None
            )
            connector = self._connector_resolver(bundle.datasource)
            guarded_result = None
            qres: QueryResult | None = None
            repair_attempts = 0
            repair_limit = min(MAX_REPAIR_ATTEMPTS, MAX_LLM_CALLS_PER_ASK - calls_used)
            multi = compiled is not None and bool(compiled.inputs)
            if (
                multi
                or fallback
                or private_sql
                or resolution.choices
                or (
                    track == "track1_spec"
                    and (track_hint == "track1_spec" or not bundle.dataset.allow_track2_sql)
                )
            ):
                repair_limit = 0
            current_sql = raw_sql
            async_submitted = False

            while True:
                yield StageEvent(stage="guardrail", message="sqlglot AST 安全校验与 RLS/CLS 改写")
                step_num += 1
                gr_start = _offset()
                try:
                    if multi and compiled:
                        inputs = guard_inputs(compiled, bundle, user_ctx, self._guardrail)
                        guarded_result = inputs[0]
                    else:
                        guarded_result = self._guardrail.validate_and_rewrite(
                            current_sql,
                            user_ctx=user_ctx,
                            dataset_cfg=guard_cfg,
                            source_dialect=bundle.dialect,
                        )
                    if fallback:
                        trace.generated_sql = trace_sql(current_sql)
                    gr_dur = max(1, _offset() - gr_start)
                    gr_step = await self._add_step(
                        trace.id,
                        parent_step_id=root_step.id,
                        span_kind="GUARDRAIL",
                        name="sqlglot AST 安全校验与 RLS/CLS 改写",
                        stage="guardrail",
                        status="ok",
                        start_offset_ms=gr_start,
                        duration_ms=gr_dur,
                        summary=(
                            f"RLS={len(guarded_result.applied_rls_policies)} · "
                            f"CLS={len(guarded_result.applied_cls_columns)} · "
                            f"LIMIT={guarded_result.enforced_limit}"
                        ),
                        before_sql=trace_sql(current_sql),
                        after_sql=trace_sql(guarded_result.guarded_sql),
                        attributes={
                            "rls_policies": guarded_result.applied_rls_policies,
                            "cls_columns": guarded_result.applied_cls_columns,
                            "enforced_limit": guarded_result.enforced_limit,
                            "private_sql": private_sql,
                        },
                    )
                    yield _step_event(
                        step_id=gr_step.id,
                        num=step_num,
                        span_kind="GUARDRAIL",
                        name="AST 安全校验与权限改写",
                        category="ast",
                        start_ms=gr_start,
                        dur_ms=gr_dur,
                        status="ok",
                        summary=(
                            f"通过只读校验，注入 {len(guarded_result.applied_rls_policies)} 条 RLS"
                            if include_dev
                            else "已完成只读安全校验与权限范围应用。"
                        ),
                        include_dev=include_dev,
                        sql_diff={
                            "before": trace_sql(current_sql),
                            "after": trace_sql(guarded_result.guarded_sql),
                        }
                        if include_dev
                        else None,
                    )
                except QueryGuardError as gr_exc:
                    gr_dur = max(1, _offset() - gr_start)
                    can_repair_guard = (
                        gr_exc.reason_code in _REPAIRABLE_GUARD_CODES
                        and repair_attempts < repair_limit
                        and can_use_llm
                        and self._llm is not None
                    )
                    if not can_repair_guard:
                        trace.guard_status = "blocked"
                        trace.guard_notes_json = [gr_exc.reason_code]
                        trace.execution_status = "blocked"
                        trace.error_code = gr_exc.reason_code
                        trace.error_message = "Query blocked by AST security guardrail"
                        trace.duration_ms = _offset()
                        blk_step = await self._add_step(
                            trace.id,
                            parent_step_id=root_step.id,
                            span_kind="GUARDRAIL",
                            name="sqlglot AST 安全拦截",
                            stage="guardrail",
                            status="blocked",
                            start_offset_ms=gr_start,
                            duration_ms=gr_dur,
                            summary=f"Blocked: {gr_exc.reason_code}",
                            before_sql=None if fallback else trace_sql(current_sql),
                            error_code=gr_exc.reason_code,
                            error_message="Query blocked by AST security guardrail",
                            attributes={"private_sql": private_sql},
                        )
                        _finalize_root(
                            "blocked",
                            summary=f"AST 安全拦截 ({gr_exc.reason_code})",
                            error_code=gr_exc.reason_code,
                        )
                        yield _step_event(
                            step_id=blk_step.id,
                            num=step_num,
                            span_kind="GUARDRAIL",
                            name="安全拦截",
                            category="blocked",
                            start_ms=gr_start,
                            dur_ms=gr_dur,
                            status="blocked",
                            summary="请求未通过安全或权限校验，已被拦截。",
                            include_dev=include_dev,
                        )
                        await self._session.commit()
                        yield ErrorEvent(
                            code=gr_exc.reason_code,
                            detail=(
                                f"AST 安全网关已拦截 ({gr_exc.reason_code})"
                                if include_dev
                                else "当前请求未通过只读安全或权限校验，已被系统拦截。"
                            ),
                            request_id=req_id,
                        )
                        yield DoneEvent(query_trace_id=trace_id_str, status="failed")
                        return

                    # Attempt controlled repair via LLMGateway (schema-only, DLP-redacted!)
                    if track == "track1_spec":
                        yield await route_repair()
                    repair_attempts += 1
                    assert self._llm is not None
                    rep_start = _offset()
                    rep_msgs = build_repair_messages(
                        restricted_columns=restricted,
                        question=rewritten_question,
                        dataset=bundle.dataset,
                        dialect=bundle.dialect,
                        failed_sql=current_sql,
                        safe_error_code=gr_exc.reason_code,
                        safe_error_hint=(
                            "请修正 SQL 语法并显式列出允许查询的字段，禁止使用 SELECT *。"
                        ),
                    )
                    rep_out, rep_gw = await call_llm(
                        response_model=Track2SQLOutput,
                        messages=rep_msgs,
                        dlp_level=dlp_level,
                        domain_id=bundle.domain.id,
                        dataset_id=bundle.dataset.id,
                        referenced_tables=[bundle.dataset.source_table],
                        metadata={"content_kind": "schema"},
                        user_id=user_ctx.user_id,
                        query_trace_id=trace.id,
                        stage="repair",
                        step_name=f"受控 SQL 自修复 #{repair_attempts}（DLP 脱敏）",
                        request_id=req_id,
                    )
                    await self._enrich_llm_step(
                        rep_gw, start_offset_ms=rep_start, parent_step_id=root_step.id
                    )
                    old_sql = current_sql
                    current_sql = rep_out.sql.strip()
                    rep_step = await self._add_step(
                        trace.id,
                        parent_step_id=root_step.id,
                        span_kind="CHAIN",
                        name=f"AST 自修复决策 #{repair_attempts}",
                        stage="repair",
                        status="repair",
                        start_offset_ms=rep_start,
                        duration_ms=max(1, _offset() - rep_start),
                        summary=f"因 {gr_exc.reason_code} 触发受控修复",
                        before_sql=old_sql,
                        after_sql=trace_sql(current_sql),
                        error_code=gr_exc.reason_code,
                        attributes={
                            "is_repair": True,
                            "repair_succeeded": True,
                            "private_sql": private_sql,
                        },
                    )
                    step_num += 1
                    yield _step_event(
                        step_id=rep_step.id,
                        num=step_num,
                        span_kind="CHAIN",
                        name="受控修复",
                        category="repair",
                        start_ms=rep_start,
                        dur_ms=max(1, _offset() - rep_start),
                        status="repair",
                        summary="查询已自动完成受控修复并重新校验。",
                        include_dev=include_dev,
                    )
                    continue

                # Execute explain check for async recommendation
                trace.guarded_sql = trace_sql(guarded_result.guarded_sql)
                trace.guard_status = "pass"
                trace.guard_notes_json = [
                    *(f"RLS:{p}" for p in guarded_result.applied_rls_policies),
                    *(f"CLS:{c}" for c in guarded_result.applied_cls_columns),
                    *guarded_result.warnings,
                ]

                yield StageEvent(stage="execute", message="只读数据源执行查询")
                step_num += 1
                db_start = _offset()
                if multi and compiled and compiled_spec:
                    spans: list[QueryTraceStep] = []
                    try:
                        qres = await execute_inputs(
                            compiled, compiled_spec, bundle, connector, inputs, spans, db_start
                        )
                    finally:
                        for span in spans:
                            step_num += 1
                            span.query_trace_id = trace.id
                            span.parent_step_id = root_step.id
                            span.step_order = await self._next_step_order(trace.id)
                            self._session.add(span)
                            await self._session.flush()
                    for span in spans:
                        yield _step_event(
                            step_id=span.id,
                            num=span.step_order,
                            span_kind=span.span_kind,
                            name=span.name,
                            category="db",
                            start_ms=span.start_offset_ms,
                            dur_ms=span.duration_ms,
                            status=span.status,
                            summary=span.summary,
                            include_dev=include_dev,
                        )
                    await self._add_step(
                        trace.id,
                        parent_step_id=root_step.id,
                        span_kind="DB",
                        stage="execute",
                        name="执行受控单表计算计划",
                        status="ok",
                        start_offset_ms=db_start,
                        duration_ms=qres.duration_ms,
                        summary=f"完成 {len(inputs)} 条受控查询",
                        attributes={"row_count": qres.row_count, "input_queries": len(inputs)},
                    )
                    break
                try:
                    est = await connector.explain_query(guarded_result.guarded_sql)
                except Exception as explain_exc:
                    logger.debug("Explain probe skipped: %s", type(explain_exc).__name__)
                    est = None
                try:
                    if est and est.recommend_async:
                        handle = await connector.submit_async(
                            guarded_result.guarded_sql,
                            timeout_seconds=min(bundle.datasource.default_timeout_seconds, 300),
                            max_rows=guarded_result.enforced_limit,
                        )
                        finish_fallback("submitted")
                        async_submitted = True
                        trace.execution_status = "async_submitted"
                        trace.duration_ms = _offset()
                        await self._add_step(
                            trace.id,
                            parent_step_id=root_step.id,
                            span_kind="DB",
                            name="提交异步大查询作业",
                            stage="execute",
                            status="ok",
                            start_offset_ms=db_start,
                            duration_ms=max(1, _offset() - db_start),
                            summary=f"预估扫描较大，已转异步作业 {handle.job_id}",
                            after_sql=trace_sql(guarded_result.guarded_sql),
                            attributes={"job_id": handle.job_id},
                        )
                        _finalize_root(
                            "ok",
                            summary=f"已转异步作业 {handle.job_id}",
                            output_payload={
                                "status": "async_submitted",
                                "job_id": handle.job_id,
                            },
                        )
                        final_meta["status"] = "async_submitted"
                        final_meta["job_id"] = handle.job_id
                        await self._session.commit()
                        if on_complete is not None:
                            await on_complete(final_meta)
                        yield AsyncJobEvent(
                            job_id=handle.job_id,
                            status="queued",
                            message="预估扫描量较大，已自动提交后台异步查询队列。",
                            poll_after_ms=2000,
                        )
                        yield DoneEvent(query_trace_id=trace_id_str, status="async_submitted")
                        return
                    qres = await connector.execute_sync(
                        guarded_result.guarded_sql,
                        timeout_seconds=min(bundle.datasource.default_timeout_seconds, 30),
                        max_rows=guarded_result.enforced_limit,
                    )
                    finish_fallback("executed")
                    db_dur = max(1, _offset() - db_start)
                    db_step = await self._add_step(
                        trace.id,
                        parent_step_id=root_step.id,
                        span_kind="DB",
                        name="只读数据源执行查询",
                        stage="execute",
                        status="ok",
                        start_offset_ms=db_start,
                        duration_ms=db_dur,
                        summary=f"返回 {qres.row_count} 行（truncated={qres.truncated}）",
                        after_sql=trace_sql(guarded_result.guarded_sql),
                        attributes={
                            "row_count": qres.row_count,
                            "truncated": qres.truncated,
                            "private_sql": private_sql,
                        },
                    )
                    yield _step_event(
                        step_id=db_step.id,
                        num=step_num,
                        span_kind="DB",
                        name="只读数据源执行",
                        category="db",
                        start_ms=db_start,
                        dur_ms=db_dur,
                        status="ok",
                        summary=(
                            f"返回 {qres.row_count} 行结果"
                            if include_dev
                            else "已在只读数据源完成查询并返回结果。"
                        ),
                        include_dev=include_dev,
                    )
                    break
                except Exception as db_exc:
                    db_dur = max(1, _offset() - db_start)
                    safe_code, safe_hint = _sanitize_db_error_for_repair(db_exc)
                    logger.warning(
                        "NL2SQL DB execution failed trace=%s code=%s err_type=%s",
                        trace.id,
                        safe_code,
                        type(db_exc).__name__,
                    )
                    if repair_attempts < repair_limit and can_use_llm and self._llm:
                        if track == "track1_spec":
                            yield await route_repair()
                        repair_attempts += 1
                        rep_start = _offset()
                        # NEVER pass raw DB exception text or stack trace to LLMGateway!
                        rep_msgs = build_repair_messages(
                            restricted_columns=restricted,
                            question=rewritten_question,
                            dataset=bundle.dataset,
                            dialect=bundle.dialect,
                            failed_sql=current_sql,
                            safe_error_code=safe_code,
                            safe_error_hint=safe_hint,
                        )
                        try:
                            rep_out, rep_gw = await call_llm(
                                response_model=Track2SQLOutput,
                                messages=rep_msgs,
                                dlp_level=dlp_level,
                                domain_id=bundle.domain.id,
                                dataset_id=bundle.dataset.id,
                                referenced_tables=[bundle.dataset.source_table],
                                metadata={"content_kind": "schema"},
                                user_id=user_ctx.user_id,
                                query_trace_id=trace.id,
                                stage="repair",
                                step_name=f"DB 错误受控自修复 #{repair_attempts}（已脱敏）",
                                request_id=req_id,
                            )
                        except (EgressBlockedError, LLMProviderError):
                            trace.execution_status = "failed"
                            trace.error_code = safe_code
                            trace.error_message = safe_hint
                            trace.duration_ms = _offset()
                            await self._session.commit()
                            yield ErrorEvent(
                                code=safe_code,
                                detail=(
                                    safe_hint if include_dev else "查询执行失败，请调整问题后重试。"
                                ),
                                request_id=req_id,
                            )
                            yield DoneEvent(query_trace_id=trace_id_str, status="failed")
                            return

                        await self._enrich_llm_step(
                            rep_gw, start_offset_ms=rep_start, parent_step_id=root_step.id
                        )
                        old_sql = current_sql
                        current_sql = rep_out.sql.strip()
                        rep_step = await self._add_step(
                            trace.id,
                            parent_step_id=root_step.id,
                            span_kind="CHAIN",
                            name=f"DB 错误自修复决策 #{repair_attempts}",
                            stage="repair",
                            status="repair",
                            start_offset_ms=rep_start,
                            duration_ms=max(1, _offset() - rep_start),
                            summary=f"{safe_code}: {safe_hint}",
                            before_sql=old_sql,
                            after_sql=trace_sql(current_sql),
                            error_code=safe_code,
                            error_message=safe_hint,
                            attributes={
                                "is_repair": True,
                                "repair_succeeded": True,
                                "private_sql": private_sql,
                            },
                        )
                        step_num += 1
                        yield _step_event(
                            step_id=rep_step.id,
                            num=step_num,
                            span_kind="CHAIN",
                            name="受控修复",
                            category="repair",
                            start_ms=rep_start,
                            dur_ms=max(1, _offset() - rep_start),
                            status="repair",
                            summary="查询已自动完成受控修复并重新校验。",
                            include_dev=include_dev,
                        )
                        continue

                    trace.execution_status = "failed"
                    trace.error_code = safe_code
                    trace.error_message = safe_hint
                    trace.duration_ms = _offset()
                    err_step = await self._add_step(
                        trace.id,
                        parent_step_id=root_step.id,
                        span_kind="DB",
                        name="只读数据源执行失败",
                        stage="execute",
                        status="error",
                        start_offset_ms=db_start,
                        duration_ms=db_dur,
                        summary=safe_hint,
                        after_sql=trace_sql(guarded_result.guarded_sql),
                        error_code=safe_code,
                        error_message=safe_hint,
                        attributes={"private_sql": private_sql},
                    )
                    _finalize_root("error", summary=safe_code, error_code=safe_code)
                    yield _step_event(
                        step_id=err_step.id,
                        num=step_num,
                        span_kind="DB",
                        name="只读查询失败",
                        category="repair",
                        start_ms=db_start,
                        dur_ms=db_dur,
                        status="error",
                        summary="当前步骤执行异常，已按权限脱敏。",
                        include_dev=include_dev,
                    )
                    await self._session.commit()
                    yield ErrorEvent(
                        code=safe_code,
                        detail=safe_hint if include_dev else "查询执行失败，请稍后重试。",
                        request_id=req_id,
                    )
                    yield DoneEvent(query_trace_id=trace_id_str, status="failed")
                    return

            if async_submitted or qres is None or guarded_result is None:
                return

            # --------------------------------------------------------------
            # STAGE 6: ChartSpec + Local Rule-Template Summary (0 LLM calls)
            # --------------------------------------------------------------
            yield StageEvent(stage="summary", message="生成本地规则模板摘要与图表推荐")
            step_num += 1
            sum_start = _offset()
            safe_rows = _normalize_row_values(qres.rows)
            time_dims = {d.code for d in bundle.dimensions if d.is_time_dimension}
            chart_spec = recommend_chart_spec(
                columns=qres.columns,
                column_types=qres.column_types,
                rows=safe_rows,
                time_dimensions=time_dims,
                spec=compiled_spec,
            )
            summary_text = generate_local_summary(
                question=rewritten_question,
                columns=qres.columns,
                rows=safe_rows,
                truncated=qres.truncated,
                metric_names=resolved_metric_names or None,
                metric_columns=resolved_metric_cols or None,
                dimension_columns=resolved_dim_cols or None,
                rls_applied=guarded_result.applied_rls_policies,
                no_egress=bundle.no_egress,
                is_recompute=False,
            )
            dlp_total = await self._resolve_latest_dlp_count(trace.id)
            sum_dur = max(1, _offset() - sum_start)
            sum_step = await self._add_step(
                trace.id,
                parent_step_id=root_step.id,
                span_kind="CHAIN",
                name="本地规则模板摘要与图表推荐（0 行明细出网）",
                stage="summary",
                status="ok",
                start_offset_ms=sum_start,
                duration_ms=sum_dur,
                summary=f"chart={chart_spec.chart_type} · dlp_redactions={dlp_total}",
                output_payload={
                    "chart_type": chart_spec.chart_type,
                    "row_count": qres.row_count,
                    "truncated": qres.truncated,
                    "dlp_redaction_count": dlp_total,
                }
                if include_dev
                else None,
                attributes={
                    "chart_type": chart_spec.chart_type,
                    "dlp_redaction_count": dlp_total,
                    "summary_mode": "local_template",
                },
            )
            yield _step_event(
                step_id=sum_step.id,
                num=step_num,
                span_kind="CHAIN",
                name="本地业务摘要",
                category="summary",
                start_ms=sum_start,
                dur_ms=sum_dur,
                status="ok",
                summary="已基于本地规则生成业务摘要。",
                include_dev=include_dev,
            )

            # Finalize trace
            trace.execution_status = "completed"
            trace.row_count = qres.row_count
            trace.duration_ms = _offset()
            _finalize_root(
                "ok",
                summary=f"track={track} · rows={qres.row_count} · llm_calls={trace.llm_call_count}",
                output_payload={
                    "status": "completed",
                    "track": track,
                    "selection_branch": selection.branch,
                    "selected_dataset": bundle.dataset.code,
                    "row_count": qres.row_count,
                    "llm_call_count": trace.llm_call_count,
                },
            )

            switches = (
                alternatives(resolution, compiled_spec, user_ctx.user_id, bundle.dataset.id)
                if compiled_spec
                else []
            )
            interpretation = explanation if include_dev else _safe_business_interpretation(track)
            if resolution.notes:
                interpretation += " · " + " · ".join(resolution.notes)
            final_meta = {
                "dataset_id": str(bundle.dataset.id),
                "dimension_anchors": [f.field for f in compiled_spec.filters]
                if compiled_spec
                else [],
                "query_trace_id": trace.id,
                "status": "completed",
                "track": track,
                "caliber_badge": badge,
                "explanation": interpretation,
                "spec": trace.spec_json,
                "guarded_sql": trace_sql(guarded_result.guarded_sql),
                "columns": qres.columns,
                "column_types": qres.column_types,
                "rows": safe_rows,
                "row_count": qres.row_count,
                "truncated": qres.truncated,
                "chart_spec": chart_spec.model_dump(mode="json"),
                "summary": summary_text,
                "dlp_level": dlp_level,
            }
            await self._session.commit()
            if on_complete is not None:
                await on_complete(final_meta)

            yield InterpretationEvent(
                track=track,
                caliber_badge=badge,
                explanation=interpretation,
                match_notes=resolution.notes,
                disambiguation_alternatives=switches,
                sql_preview=trace_sql(guarded_result.guarded_sql) if include_dev else None,
                spec=compiled_spec if include_dev and not private_sql else None,
            )
            yield ResultEvent(
                caliber_badge=badge,
                columns=qres.columns,
                column_types=qres.column_types,
                rows=safe_rows,
                row_count=qres.row_count,
                truncated=qres.truncated,
                duration_ms=qres.duration_ms,
                chart_hint=chart_spec.chart_type,
                chart_spec=chart_spec,
            )
            yield SummaryEvent(content=summary_text, dlp_level=dlp_level)
            yield DoneEvent(query_trace_id=trace_id_str, status="completed")

        except EgressBlockedError as exc:
            trace.guard_status = "blocked"
            trace.execution_status = "blocked"
            trace.error_code = exc.code
            trace.error_message = redact_text(exc.detail)
            trace.duration_ms = _offset()
            _finalize_root("blocked", summary=exc.code, error_code=exc.code)
            await self._session.commit()
            yield ErrorEvent(
                code=exc.code,
                detail=(
                    f"LLM 出网 DLP 策略已阻断 ({', '.join(exc.matched_rules)})"
                    if include_dev
                    else "当前数据受高敏防出网策略保护，已切换至本地模式。"
                ),
                request_id=req_id,
            )
            yield DoneEvent(query_trace_id=trace_id_str, status="failed")
        except AppError as exc:
            if isinstance(exc, ForbiddenError):
                trace.execution_status = "blocked"
                trace.guard_status = "blocked"
                _finalize_root("blocked", summary=exc.code, error_code=exc.code)
            else:
                trace.execution_status = "failed"
                if trace.guard_status == "pending":
                    trace.guard_status = "skipped"
                _finalize_root("error", summary=exc.code, error_code=exc.code)
            trace.error_code = exc.code
            trace.error_message = redact_text(exc.detail)
            trace.duration_ms = _offset()
            await self._session.commit()
            yield ErrorEvent(
                code=exc.code,
                detail=exc.detail if include_dev else "查询未能完成，请稍后重试。",
                request_id=req_id,
            )
            yield DoneEvent(query_trace_id=trace_id_str, status="failed")
        except Exception as exc:
            logger.exception("Unexpected error in NL2SQLOrchestrator: %s", type(exc).__name__)
            trace.execution_status = "failed"
            trace.error_code = "NL2SQL_INTERNAL_ERROR"
            trace.error_message = type(exc).__name__
            trace.duration_ms = _offset()
            _finalize_root(
                "error", summary="NL2SQL_INTERNAL_ERROR", error_code="NL2SQL_INTERNAL_ERROR"
            )
            await self._session.commit()
            yield ErrorEvent(
                code="NL2SQL_INTERNAL_ERROR",
                detail="查询编排异常，请稍后重试。",
                request_id=req_id,
            )
            yield DoneEvent(query_trace_id=trace_id_str, status="failed")
