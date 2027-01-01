"""Multi-candidate single-table selection with explicit evidence scoring and audit output."""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.logging import redact_text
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
from app.modules.access.engine import extract_column_names, fields, restricted_columns_by_dataset
from app.modules.catalog_policy import (
    ambiguous_datasets,
    authorized_names,
    column_grants,
    column_terms,
    field_names,
    metric_key,
    permitted_columns,
    physical_inventory,
    usable_metric,
)
from app.modules.datasources.service import can_access_datasource
from app.modules.nl2sql.contracts import ClarificationEvent, ClarificationOption
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle, resolve_dataset_bundle
from app.modules.nl2sql.table_catalog_retrieval import (
    build_catalog_entry_corpus,
    build_dataset_only_corpus,
    business_label,
    check_core_term_coverage,
    extract_core_business_terms,
)
from app.modules.query_guard import UserSecurityContext
from app.modules.query_guard.rules import normalize_dialect
from app.modules.semantic.retrieval import _pure_keyword_score_detail
from app.modules.semantic.schemas import SemanticSearchHit

SCORE_WEIGHTS: dict[str, float] = {
    "metric": 0.28,
    "dimension_filter": 0.22,
    "time": 0.15,
    "granularity": 0.09,
    "semantic": 0.18,
    "authority": 0.08,
}

# Coarsest -> finest ordering for safe roll-up compatibility checks.
_GRAIN_RANK: dict[str, int] = {
    "year": 0,
    "quarter": 1,
    "month": 2,
    "week": 3,
    "day": 4,
    "hour": 5,
}

_TIME_INTENT_RE = re.compile(
    r"(今年|去年|前年|本年|本月|上月|上个月|本周|上周|本季|上季|二季度|一季度|三季度|四季度|"
    r"第[一二三四]季度|q[1-4]|今日|今天|昨天|昨日|近\s*\d+\s*[天周月年]|最近\s*\d+\s*[天周月年]|"
    r"\d{4}\s*[-/年]|\d{1,2}\s*月|按[日周月季年]|趋势|同比|环比|ytd|mtd|qtd|"
    r"\b(?:today|yesterday|last\s+(?:week|month|quarter|year)|this\s+(?:month|quarter|year))\b)",
    re.IGNORECASE,
)

_GRAIN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(按小时|逐时|每小时|\bhourly\b|\bhour\b)", re.IGNORECASE), "hour"),
    (re.compile(r"(按日|按天|每日|每天|逐日|昨天|昨日|今天|今日|\bdaily\b)", re.IGNORECASE), "day"),
    (re.compile(r"(按周|每周|本周|上周|\bweekly\b)", re.IGNORECASE), "week"),
    (
        re.compile(
            r"(按月|每月|逐月|本月|上月|上个月|\d{1,2}\s*月|\bmonthly\b|\bmom\b)", re.IGNORECASE
        ),
        "month",
    ),
    (
        re.compile(
            r"(按季|每季|本季|上季|第[一二三四]季度|[一二三四]季度|q[1-4]|\bquarterly\b)",
            re.IGNORECASE,
        ),
        "quarter",
    ),
    (
        re.compile(
            r"(按年|每年|今年|去年|前年|本年|同比|\byearly\b|\byoy\b|\bytd\b)", re.IGNORECASE
        ),
        "year",
    ),
)

_DIM_CUE_RE = re.compile(
    r"(?:按|各|分|每|不同|各个|按照)\s*([\u4e00-\u9fff]{1,6}|[a-zA-Z_][a-zA-Z0-9_]{1,24})"
)
_CUE_STOPWORDS = frozenset(
    {
        "天",
        "日",
        "周",
        "月",
        "季",
        "季度",
        "年",
        "时间",
        "日期",
        "统计",
        "汇总",
        "查询",
        "查看",
        "展示",
        "对比",
        "计算",
        "分析",
        "趋势",
        "同比",
        "环比",
        "占比",
        "全部",
        "所有",
        "哪些",
        "多少",
        "什么",
        "口径",
        "规则",
    }
)

_METRIC_INTENT_RE = re.compile(
    r"(数|数量|总数|件数|人次|人数|次数|总额|金额|收入|营收|销售额|利润|成本|费用|均值|平均|"
    r"占比|比例|率|同比|环比|合计|总计|汇总|累计|排名|top|\b(?:count|sum|avg|rate|ratio|total)\b)",
    re.IGNORECASE,
)

_FILTER_INTENT_RE = re.compile(
    r"(只看|仅看|仅限|限定|排除|不含|剔除|除了|大于|小于|超过|低于|高于|等于|其中|包含)",
    re.IGNORECASE,
)

_MIN_SELECT_SCORE = 0.15
_TIE_MARGIN = 0.06
_MAX_TRACE_CANDIDATES = 10
_COMPLEX_CUE_RE = re.compile(
    r"(同比|环比|占比|比例|对比|比较|趋势|排名|排行|top\s*\d+|前\s*\d+|以及|同时|分别|交叉|细分)",
    re.IGNORECASE,
)
_PII_COL_ROLES = frozenset({"pii", "secret", "credential", "sensitive"})
_LEVEL_ORDER = {"L1": 1, "L2": 2, "L3": 3}


class TableSelectionLLMOutput(BaseModel):
    """Strict output schema for bounded LLM-assisted single-table selection."""

    model_config = ConfigDict(extra="ignore")

    decision: Literal["select", "clarify"]
    selected_dataset_code: str | None = Field(default=None, max_length=128)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    reason: str = Field(default="", max_length=300)


LLMTableSelectorCallback = Callable[
    [list[dict[str, Any]], dict[str, Any], list[str], str, list[uuid.UUID], list[uuid.UUID]],
    Awaitable[tuple[TableSelectionLLMOutput | None, str | None, str | None]],
]


@dataclass
class LLMAssistTrace:
    triggered: bool = False
    trigger_reason: str | None = None
    skipped_reason: str | None = None
    allowed_candidates: list[str] = field(default_factory=list)
    decision: str | None = None
    selected_code: str | None = None
    confidence: float | None = None
    reason: str | None = None
    validation_passed: bool | None = None
    rejected_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "triggered": self.triggered,
            "trigger_reason": self.trigger_reason,
            "skipped_reason": self.skipped_reason,
            "allowed_candidates": list(self.allowed_candidates),
            "decision": self.decision,
            "selected_code": self.selected_code,
            "confidence": round(self.confidence, 4) if self.confidence is not None else None,
            "reason": self.reason,
            "validation_passed": self.validation_passed,
            "rejected_reason": self.rejected_reason,
        }


def is_complex_selection_query(
    question: str,
    signals: QuerySignals,
    top_candidates: list[CandidateScoreBreakdown],
) -> tuple[bool, str]:
    """Return (is_complex, reason). Simple queries ALWAYS return False (0 extra LLM calls)."""
    q = question.strip()
    if len(signals.dimension_cues) >= 2:
        return True, "multi_dimension_cues"
    if (
        signals.has_time_intent
        and signals.dimension_cues
        and (signals.has_filter_intent or signals.requested_granularity is not None)
    ):
        return True, "time_dim_with_filter_or_grain"
    if (
        signals.has_filter_intent
        and signals.has_metric_intent
        and (signals.has_time_intent or bool(signals.dimension_cues))
    ):
        return True, "filtered_metric_query"
    if _COMPLEX_CUE_RE.search(q) and (signals.has_time_intent or bool(signals.dimension_cues)):
        return True, "compound_analytical_intent"
    flags = sum(
        (
            int(signals.has_time_intent),
            int(bool(signals.dimension_cues)),
            int(signals.has_metric_intent),
            int(signals.has_filter_intent),
        )
    )
    if len(q) >= 28 and flags >= 2:
        return True, "long_multi_intent_query"
    gran_flags = {c.granularity_compatible for c in top_candidates}
    if True in gran_flags and (False in gran_flags or None in gran_flags):
        return True, "granularity_ambiguity"
    return False, "simple_query"


def _matched_evidence_meta(h: SemanticSearchHit) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if h.metadata.get("rrf_score") is not None:
        out["rrf_score"] = h.metadata["rrf_score"]
    if h.metadata.get("rrf_norm") is not None:
        out["rrf_norm"] = h.metadata["rrf_norm"]
    if h.metadata.get("fused_base") is not None:
        out["fused_base"] = h.metadata["fused_base"]
    if h.metadata.get("weak_vector_only") is not None:
        out["weak_vector_only"] = bool(h.metadata["weak_vector_only"])
    if isinstance(h.metadata.get("channel_scores"), dict):
        out["channel_scores"] = h.metadata["channel_scores"]
    if h.metadata.get("rerank_delta") is not None:
        out["rerank_delta"] = h.metadata["rerank_delta"]
    return out


def _is_weak_vector_only_hit(h: SemanticSearchHit, reliable_vector_threshold: float) -> bool:
    if h.metadata.get("weak_vector_only") is True:
        return True
    ch = h.metadata.get("channel_scores")
    if isinstance(ch, dict):
        kw = float(ch.get("keyword") or 0.0)
        fz = float(ch.get("fuzzy") or 0.0)
        vec = float(ch.get("vector") or 0.0)
        if kw == 0.0 and fz == 0.0 and vec > 0.0 and vec < reliable_vector_threshold:
            return True
    return h.metadata.get("match_reason") == "vector_cosine" and h.score < reliable_vector_threshold


def _truncate(text: str, max_len: int = 48) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip(" ,，、:：;；") + "…"


@dataclass
class QuerySignals:
    has_time_intent: bool = False
    requested_granularity: str | None = None
    dimension_cues: list[str] = field(default_factory=list)
    has_metric_intent: bool = False
    has_filter_intent: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_time_intent": self.has_time_intent,
            "requested_granularity": self.requested_granularity,
            "dimension_cue_count": len(self.dimension_cues),
            "has_metric_intent": self.has_metric_intent,
            "has_filter_intent": self.has_filter_intent,
        }


def extract_query_signals(question: str) -> QuerySignals:
    """Extract domain-agnostic structural intent cues from natural language."""
    q = question.strip()
    has_time = bool(_TIME_INTENT_RE.search(q))
    req_grain: str | None = None
    # Match finest explicit granularity cue mentioned in question
    for pat, grain in _GRAIN_PATTERNS:
        if pat.search(q) and (req_grain is None or _GRAIN_RANK[grain] > _GRAIN_RANK[req_grain]):
            req_grain = grain
    if req_grain is not None:
        has_time = True

    cues: list[str] = []
    for match in _DIM_CUE_RE.finditer(q):
        raw = match.group(1).strip()
        # Trim trailing particles like "的"/"内"/"中"/"上"/"下"/"里"
        cleaned = re.sub(r"[的中内上下里按各]+$", "", raw)
        # Also trim trailing filler after "的" (e.g. "地市的案件数" -> "地市")
        if "的" in cleaned:
            cleaned = cleaned.split("的", 1)[0]
        if len(cleaned) >= 2 and cleaned not in _CUE_STOPWORDS and cleaned not in cues:
            cues.append(cleaned)
    return QuerySignals(
        has_time_intent=has_time,
        requested_granularity=req_grain,
        dimension_cues=cues[:6],
        has_metric_intent=bool(_METRIC_INTENT_RE.search(q)),
        has_filter_intent=bool(_FILTER_INTENT_RE.search(q)),
    )


@dataclass
class CandidateScoreBreakdown:
    dataset_id: uuid.UUID
    code: str
    name: str
    domain_id: uuid.UUID
    datasource_id: uuid.UUID
    source_table: str
    total_score: float
    scores: dict[str, float]
    evidence_types: list[str] = field(default_factory=list)
    matched_items: list[dict[str, Any]] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    elimination_reasons: list[str] = field(default_factory=list)
    status: str = "eliminated"  # selected | eliminated | tied_candidate
    granularity_compatible: bool | None = None
    has_time_field: bool = False

    def to_trace_dict(self) -> dict[str, Any]:
        return {
            "dataset_id": str(self.dataset_id),
            "code": self.code,
            "name": self.name,
            "domain_id": str(self.domain_id),
            "datasource_id": str(self.datasource_id),
            "source_table": self.source_table,
            "total_score": round(self.total_score, 4),
            "scores": {k: round(v, 4) for k, v in self.scores.items()},
            "evidence_types": list(self.evidence_types),
            "matched_items": list(self.matched_items[:8]),
            "reasons": list(self.reasons[:8]),
            "elimination_reasons": list(self.elimination_reasons[:6]),
            "status": self.status,
            "granularity_compatible": self.granularity_compatible,
            "has_time_field": self.has_time_field,
        }


@dataclass
class Arbitration:
    level: int
    rule: str
    reason: str
    contenders: list[CandidateScoreBreakdown]
    modeled_fallback: bool = False

    def trace(self) -> dict[str, Any]:
        return {
            "arbitration_level": self.level,
            "arbitration_rule": self.rule,
            "arbitration_reason": self.reason,
            "modeled_fallback": False,
            **({"modeled_fallback_status": "planned"} if self.modeled_fallback else {}),
        }


def _choice_label(candidate: CandidateScoreBreakdown, hits: list[SemanticSearchHit]) -> str:
    label = business_label(candidate.name, candidate.code, candidate.source_table)
    asset = next((h for h in hits if h.match_source == "strong_asset"), None)
    if not asset:
        qualifier = "核心实体"
    elif asset.entity_type == "golden_sql":
        qualifier = "已验证标准问答"
    elif asset.no_egress:
        qualifier = "已认证指标"
    else:
        qualifier = business_label(
            asset.name,
            asset.code or "",
            candidate.code,
            candidate.source_table,
            fallback="已认证指标",
        )
    return _truncate(redact_text(f"{label}（{qualifier}）"), 100)


def _usable_evidence(
    question: str,
    hits: list[SemanticSearchHit],
    metrics: list[Metric],
    allowed: set[str] | None,
    *,
    denied: set[str] | None = None,
    dialect: str | None = None,
) -> set[str]:
    """Require label evidence even for a high overall score (e.g. from SQL or descriptions)."""
    by_id = {m.id: m for m in metrics}
    measures = set()
    for h in hits:
        if h.metadata.get("weak_vector_only") or h.metadata.get("entity_conflict"):
            continue
        if h.entity_type == "golden_sql" and h.match_source == "strong_asset":
            measures.add("verified_question")
        elif h.entity_type == "metric" and h.id in by_id:
            metric = by_id[h.id]
            if not usable_metric(metric, allowed, denied=denied, dialect=dialect):
                continue
            if h.match_source != "strong_asset":
                lexical, _, _ = _pure_keyword_score_detail(
                    question, metric.name, metric.synonyms_json or []
                )
                if lexical < 0.6 or h.score < 0.45:
                    continue
            # A duplicate alias of the same calculation cannot inflate coverage.
            if key := metric_key(metric, allowed, denied=denied, dialect=dialect):
                measures.add(key)
    return measures


def _arbitrate(
    scored: list[CandidateScoreBreakdown],
    catalog_rows: dict[uuid.UUID, dict[str, Any]] | None,
    grouped: dict[uuid.UUID, list[SemanticSearchHit]],
    margin: float,
    evidence: dict[uuid.UUID, set[str]],
) -> Arbitration | None:
    """Compare like evidence first. Generic dimensions never break an entity/bridge tie."""
    rows = catalog_rows or {}
    strong = {
        c.dataset_id: max(
            (
                h.score
                for h in grouped[c.dataset_id]
                if h.match_source == "strong_asset" and not h.metadata.get("entity_conflict")
            ),
            default=0.0,
        )
        for c in scored
    }
    assets = [c for c in scored if strong[c.dataset_id]]
    assets.sort(key=lambda c: -strong[c.dataset_id])
    core = [c for c in scored if c.dataset_id in rows and rows[c.dataset_id]["covered_terms"]]
    conflicts = [
        c for c in scored if any(h.metadata.get("entity_conflict") for h in grouped[c.dataset_id])
    ]
    if not core and not assets and not conflicts:
        return None

    def rank(c: CandidateScoreBreakdown) -> tuple[float, int, bool, float, float]:
        row = rows[c.dataset_id]
        semantic = evidence[c.dataset_id]
        return (
            row["coverage_ratio"],
            len(semantic),
            row["table_role"] != "bridge",
            row["name_quality"],
            row["score"],
        )

    core.sort(key=rank, reverse=True)
    best = core[0] if core else None
    if conflicts and not assets:
        contenders = ([best] if best else []) + [c for c in conflicts if c != best]
        return Arbitration(
            4,
            "entity_asset_conflict",
            "认证口径未覆盖问题中的全部核心实体，请确认查询范围。",
            contenders[:4],
        )
    if assets:
        top = assets[0]
        exact = any(h.metadata.get("whole_question") for h in grouped[top.dataset_id])
        if not exact and best and top.dataset_id != best.dataset_id:
            a = rows[best.dataset_id]
            b = rows.get(top.dataset_id, {})
            missing = set(a["covered_terms"]) - set(b.get("covered_terms", []))
            if missing and a["name_quality"] > 0:
                if round(abs(a["score"] - strong[top.dataset_id]), 8) < margin:
                    return Arbitration(
                        4,
                        "entity_asset_conflict",
                        "核心实体与认证口径指向不同数据集，置信度接近，请确认。",
                        [best, top],
                    )
                # A binding cannot override another explicitly named business entity.
                assets = [
                    c
                    for c in assets
                    if c.dataset_id in rows
                    and set(a["covered_terms"]) <= set(rows[c.dataset_id]["covered_terms"])
                ]
        if assets:
            top = assets[0]
            tied = [c for c in assets if strong[c.dataset_id] == strong[top.dataset_id]]
            if len(tied) > 1:
                if catalog_rows is None:
                    return None  # Preserve the legacy selector when no catalog was synced.
                return Arbitration(
                    4, "asset_tie", "多个授权数据集命中同等强度的业务口径。", tied[:4]
                )
            return Arbitration(
                1, "strong_asset", "命中已认证指标名称、同义词或高置信已验证标准问答。", [top]
            )
    if not best:
        return None
    if rank(best)[0] < 1.0:
        return Arbitration(4, "partial_entity", "没有单表完整覆盖问题中的核心实体。", core[:4])
    peers = [c for c in core if rank(c)[0] == rank(best)[0]]
    tied = [c for c in peers if rank(c) == rank(best)]
    if len(tied) > 1:
        return Arbitration(
            4, "entity_tie", "多个授权数据集对核心实体的覆盖和语义证据相同。", tied[:4]
        )
    fallback = rank(best)[1] == 0
    if len(peers) > 1:
        return Arbitration(
            3,
            "entity_priority",
            "核心词覆盖相同，依次比较有效语义覆盖、主表角色和名称匹配度。",
            [best],
            fallback,
        )
    return Arbitration(
        2, "core_entity", "优先覆盖核心实体的表，通用维度和业务规则仅作参考。", [best], fallback
    )


@dataclass
class TableSelectionDecision:
    branch: str
    arbitration: Arbitration | None = None
    selected_bundle: ResolvedDatasetBundle | None = None
    candidates: list[CandidateScoreBreakdown] = field(default_factory=list)
    filtered_out_summary: dict[str, int] = field(default_factory=dict)
    signals: QuerySignals = field(default_factory=QuerySignals)
    clarification: ClarificationEvent | None = None
    clarification_reason: str | None = None
    weights: dict[str, float] = field(default_factory=lambda: dict(SCORE_WEIGHTS))
    notes: list[str] = field(default_factory=list)
    llm_assist: LLMAssistTrace = field(default_factory=LLMAssistTrace)
    core_terms: list[str] = field(default_factory=list)
    gated_out_candidates: list[dict[str, Any]] = field(default_factory=list)
    unmodeled_matches: list[dict[str, Any]] = field(default_factory=list)

    def to_trace_dict(self) -> dict[str, Any]:
        ds = self.selected_bundle.dataset if self.selected_bundle is not None else None
        return {
            "branch": self.branch,
            **(self.arbitration.trace() if self.arbitration else {}),
            "selected_dataset": (
                {
                    "id": str(ds.id),
                    "code": ds.code,
                    "name": ds.name,
                    "source_table": ds.source_table,
                }
                if ds is not None and getattr(ds, "id", None) is not None
                else None
            ),
            "weights": dict(self.weights),
            "signals": self.signals.to_dict(),
            "core_terms": list(self.core_terms),
            "gated_out_candidates": list(self.gated_out_candidates[:10]),
            "unmodeled_matches": list(self.unmodeled_matches[:5]),
            "filtered_out_summary": dict(self.filtered_out_summary),
            "candidate_count": len(self.candidates),
            "candidates": [c.to_trace_dict() for c in self.candidates[:_MAX_TRACE_CANDIDATES]],
            "clarification_reason": self.clarification_reason,
            "notes": list(self.notes[:8]),
            "llm_assist": self.llm_assist.to_dict(),
        }


def _cue_matches_dataset(cue: str, dims: list[Dimension], col_texts: list[str]) -> bool:
    c_low = cue.lower()
    for d in dims:
        if not d.is_active:
            continue
        tokens = [d.name.lower(), d.code.lower(), *(s.lower() for s in (d.synonyms_json or []))]
        if any(c_low in tok or (len(tok) >= 2 and tok in c_low) for tok in tokens if tok):
            return True
    return any(c_low in col_t for col_t in col_texts)


def _evaluate_granularity(
    *,
    requested_grain: str | None,
    has_time_field: bool,
    time_dims: list[Dimension],
) -> tuple[float, bool | None, list[str], list[str]]:
    """Return (granularity_score, compatible_flag, reasons, penalties)."""
    if requested_grain is None:
        return 0.0, None, [], []
    if not has_time_field:
        return 0.0, False, [], [f"缺少支持 {requested_grain} 粒度的可用时间字段"]

    req_rank = _GRAIN_RANK[requested_grain]
    # Check explicit allowed_granularities_json on active time dimensions
    if time_dims:
        any_explicit_allowed = False
        any_compatible = False
        only_grains: list[str] = []
        for td in time_dims:
            allowed = [str(g).lower() for g in (td.allowed_granularities_json or []) if g]
            default_g = (td.default_time_granularity or "").lower()
            if allowed:
                any_explicit_allowed = True
                only_grains.extend(allowed)
                if requested_grain in allowed or any(
                    g in _GRAIN_RANK and _GRAIN_RANK[g] >= req_rank for g in allowed
                ):
                    any_compatible = True
            elif default_g and default_g in _GRAIN_RANK:
                if _GRAIN_RANK[default_g] >= req_rank:
                    any_compatible = True
                    return (
                        0.85,
                        True,
                        [f"时间维度默认粒度 {default_g} 可聚合至 {requested_grain}"],
                        [],
                    )
                else:
                    return (
                        0.0,
                        False,
                        [],
                        [f"时间粒度不兼容：默认粒度为 {default_g}，无法细化至 {requested_grain}"],
                    )
        if any_explicit_allowed:
            if any_compatible:
                return (
                    1.0,
                    True,
                    [f"时间维度支持 {requested_grain} 粒度聚合"],
                    [],
                )
            uniq = sorted(set(only_grains))
            return (
                0.0,
                False,
                [],
                [f"时间粒度不兼容：仅支持 {', '.join(uniq)}，无法满足 {requested_grain}"],
            )
    # Time column exists without explicit grain metadata: give ZERO free granularity score
    # so missing metadata never inflates score!
    return 0.0, None, [], []


def metric_clarification(
    bundle: ResolvedDatasetBundle, metrics: tuple[Metric, Metric]
) -> ClarificationEvent:
    import sqlglot
    from sqlglot import exp

    from app.modules.access.engine import extract_column_names
    from app.modules.catalog_policy import authorized_names, safe_text
    from app.modules.query_guard.rules import normalize_dialect

    ds = bundle.dataset
    physical, complete = physical_inventory(bundle.catalog_entry)
    cls_denied = {r.column_name.casefold() for r in bundle.cls_rules if r.action != "allow"}
    sensitive_cols: set[str] = set()
    for dim in bundle.dimensions:
        if dim.is_active and (dim.is_sensitive or dim.no_egress):
            sensitive_cols.update(extract_column_names(dim.column_expr) or field_names(ds))
    ds_fields = field_names(ds)
    allowed = authorized_names(ds, cls_denied | sensitive_cols)
    denied = (physical | ds_fields | cls_denied | sensitive_cols) - allowed
    norm_dialect = normalize_dialect(bundle.dialect)
    identities = [
        *(m.code for m in metrics),
        ds.code,
        ds.source_table,
        ds.source_schema or "",
        *ds_fields,
        *physical,
        *denied,
    ]

    # Safe Chinese business labels for authorized columns (never raw column identifiers).
    col_labels: dict[str, str] = {}
    if complete and not bundle.no_egress:
        for dim in bundle.dimensions:
            if not dim.is_active or dim.is_sensitive or dim.no_egress:
                continue
            d_cols = extract_column_names(dim.column_expr)
            if d_cols and len(d_cols) == 1:
                col_cf = next(iter(d_cols))
                if col_cf in allowed:
                    lbl = business_label(
                        safe_text(dim.name, denied, complete), *identities, fallback=""
                    )
                    if lbl:
                        col_labels[col_cf] = lbl
        for col in ds.columns_json or []:
            if not isinstance(col, dict):
                continue
            cname = str(col.get("name") or "").strip().casefold()
            if cname not in allowed or cname in col_labels:
                continue
            if str(col.get("role") or "").strip().casefold() in {
                "pii",
                "secret",
                "credential",
                "sensitive",
            }:
                continue
            raw_comment = str(col.get("comment") or col.get("description") or "").strip()
            lbl = business_label(safe_text(raw_comment, denied, complete), *identities, fallback="")
            if lbl:
                col_labels[cname] = lbl

    parsed_info: list[dict[str, Any]] = []
    for metric in metrics:
        label = business_label(
            safe_text(metric.name, denied, complete), *identities, fallback="业务指标"
        )
        key = metric_key(metric, allowed, denied=denied, dialect=norm_dialect) or ""
        aggregate = next(
            (
                desc
                for prefix, desc in [
                    ("COUNT(*)", "记录总数"),
                    ("COUNT(DISTINCT", "去重计数"),
                    ("COUNT(", "非空值计数"),
                    ("SUM(", "合计"),
                    ("AVG(", "平均值"),
                    ("MIN(", "最小值"),
                    ("MAX(", "最大值"),
                ]
                if key.startswith(prefix)
            ),
            "认证口径",
        )
        can_show_text = complete and not (bundle.no_egress or metric.no_egress)
        desc_phrase = (
            business_label(
                safe_text(metric.description or "", denied, complete), *identities, fallback=""
            )
            if can_show_text
            else ""
        )
        if desc_phrase == label:
            desc_phrase = ""
        m_meta = metric.metadata_json or {}
        biz_def = (
            business_label(
                safe_text(str(m_meta.get("biz_def") or ""), denied, complete),
                *identities,
                fallback="",
            )
            if can_show_text
            else ""
        )
        if biz_def == label:
            biz_def = ""
        syn_phrases: list[str] = []
        if can_show_text:
            for raw in [*(metric.synonyms_json or []), *(m_meta.get("aliases") or [])]:
                p = business_label(safe_text(str(raw), denied, complete), *identities, fallback="")
                if p and p != label and p not in syn_phrases:
                    syn_phrases.append(p)
        cols: set[str] = set()
        has_cond = False
        has_ratio = False
        if key and metric.compute_mode != "python":
            try:
                node = sqlglot.parse_one(key, read=norm_dialect)
                cols = {
                    c.name.casefold()
                    for c in node.find_all(exp.Column)
                    if c.name.casefold() in allowed
                }
                has_cond = bool(node.find(exp.Filter, exp.Case, exp.If))
                has_ratio = bool(node.find(exp.Div))
            except (sqlglot.errors.SqlglotError, ValueError, TypeError):
                pass
        raw_unit = (metric.unit or "").strip()
        unit_label = (
            raw_unit
            if raw_unit
            and re.fullmatch(r"[\u4e00-\u9fff%‰]{1,8}", raw_unit)
            and not any(i and i in raw_unit for i in identities)
            else ""
        )
        raw_ver = (metric.version or "").strip()
        ver_label = raw_ver if re.fullmatch(r"v?\d+(?:\.\d+)*", raw_ver, re.I) else ""
        parsed_info.append(
            {
                "metric": metric,
                "label": label,
                "aggregate": aggregate,
                "desc": desc_phrase,
                "biz_def": biz_def,
                "syns": syn_phrases,
                "cols": cols,
                "has_cond": has_cond,
                "has_ratio": has_ratio,
                "unit": unit_label,
                "version": ver_label,
            }
        )

    same_agg_no_desc = parsed_info[0]["aggregate"] == parsed_info[1]["aggregate"] and (
        not parsed_info[0]["desc"]
        or not parsed_info[1]["desc"]
        or parsed_info[0]["desc"] == parsed_info[1]["desc"]
    )
    options = []
    for idx, info in enumerate(parsed_info):
        other = parsed_info[1 - idx]
        parts: list[str] = []
        if info["desc"] and info["desc"] != other["desc"]:
            parts.append(info["desc"])
        elif same_agg_no_desc:
            if info["biz_def"] and info["biz_def"] != other["biz_def"]:
                parts.append(info["biz_def"])
            unique_syns = [s for s in info["syns"] if s not in other["syns"]]
            if not parts and unique_syns:
                parts.append(unique_syns[0])
            if not (bundle.no_egress or info["metric"].no_egress):
                unique_cols = sorted(
                    col_labels[c] for c in (info["cols"] - other["cols"]) if c in col_labels
                )
                if unique_cols:
                    parts.append(f"按{unique_cols[0]}")
            if info["has_cond"] != other["has_cond"]:
                parts.append("含条件筛选" if info["has_cond"] else "无条件筛选")
            if info["has_ratio"] != other["has_ratio"]:
                parts.append("含比率计算" if info["has_ratio"] else "基础聚合")
            if info["unit"] and info["unit"] != other["unit"]:
                parts.append(f"单位{info['unit']}")
            if not parts and info["version"] and info["version"] != other["version"]:
                parts.append(f"版本{info['version']}")
        parts.append(info["aggregate"])
        parts.append(f"口径{idx + 1}")
        metric = info["metric"]
        options.append(
            ClarificationOption(
                label=f"{info['label']}（{'，'.join(parts)}）",
                value=str(metric.id),
                metric_id=str(metric.id),
            )
        )
    return ClarificationEvent(question="命中多个不同口径指标，请选择。", options=options)


def _detect_metric_conflict(
    *,
    question: str,
    metric_hits: list[SemanticSearchHit],
    metrics: list[Metric],
    dialect: str | None = None,
) -> tuple[Metric, Metric] | None:
    """Detect two competing active metrics in the selected dataset with differing expressions."""
    if len(metric_hits) < 2:
        return None
    q_low = question.lower()
    metric_by_id = {m.id: m for m in metrics if m.is_active}
    ranked_ms: list[tuple[SemanticSearchHit, Metric]] = []
    seen_keys: set[str] = set()
    for h in sorted(metric_hits, key=lambda x: x.score, reverse=True):
        m = metric_by_id.get(h.id)
        if m is None or m.status != "certified":
            continue
        key = metric_key(m, None, dialect=dialect)
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        ranked_ms.append((h, m))

    if len(ranked_ms) < 2:
        return None
    h1, m1 = ranked_ms[0]
    h2, m2 = ranked_ms[1]
    if h1.score < 0.55 or (h1.score - h2.score) > 0.04:
        return None

    # Ignore if the question explicitly names one metric's code/name and not the other
    m1_exact = m1.code.lower() in q_low or (len(m1.name) >= 2 and m1.name.lower() in q_low)
    m2_exact = m2.code.lower() in q_low or (len(m2.name) >= 2 and m2.name.lower() in q_low)
    if m1_exact != m2_exact:
        return None

    return m1, m2


async def load_authorized_datasources(
    session: AsyncSession,
    *,
    user_ctx: UserSecurityContext,
    datasource_id: uuid.UUID | None = None,
) -> tuple[set[uuid.UUID], dict[str, int]]:
    """Return IDs of active datasources accessible to caller, plus exclusion stats."""
    stmt = select(DataSource).where(DataSource.tenant_id == user_ctx.effective_tenant_id)
    if datasource_id is not None:
        stmt = stmt.where(DataSource.id == datasource_id)
    rows = list((await session.execute(stmt)).scalars().all())
    allowed: set[uuid.UUID] = set()
    stats: dict[str, int] = {}
    for ds in rows:
        if not ds.is_active:
            stats["inactive_datasource"] = stats.get("inactive_datasource", 0) + 1
            continue
        if not can_access_datasource(ds, user_ctx):
            stats["inaccessible_datasource"] = stats.get("inaccessible_datasource", 0) + 1
            continue
        allowed.add(ds.id)
    return allowed, stats


async def select_candidate_table(
    session: AsyncSession,
    *,
    question: str,
    hits: list[SemanticSearchHit],
    open_entity_dataset_ids: set[uuid.UUID],
    user_ctx: UserSecurityContext,
    domain_obj: Domain | None,
    datasource_id: uuid.UUID | None,
    allowed_datasource_ids: set[uuid.UUID],
    anchored_table: str | None,
    dataset_ref: str | None,
    default_dataset_id: uuid.UUID | None,
    dataset_id_is_session: bool = False,
    allow_unique_default: bool = False,
    clarification_selected: bool = False,
    ds_filter_stats: dict[str, int] | None = None,
    llm_assist_enabled: bool = False,
    llm_assist_margin: float = 0.10,
    llm_assist_min_score: float = _MIN_SELECT_SCORE,
    llm_assist_max_candidates: int = 5,
    llm_assist_min_confidence: float = 0.70,
    llm_selector_callback: LLMTableSelectorCallback | None = None,
    reliable_vector_threshold: float = 0.62,
    core_terms: list[str] | None = None,
    catalog_entries_by_ds_id: dict[uuid.UUID, TableCatalogEntry] | None = None,
    catalog_corpora_by_ds_id: dict[uuid.UUID, str] | None = None,
    catalog_allowed_columns_by_ds_id: dict[uuid.UUID, set[str]] | None = None,
    catalog_denied_columns_by_ds_id: dict[uuid.UUID, set[str]] | None = None,
    catalog_inventory_complete_by_ds_id: dict[uuid.UUID, bool] | None = None,
    catalog_unmodeled_matches: list[dict[str, Any]] | None = None,
    allow_unmodeled_fallback: bool = True,
    catalog_rows: dict[uuid.UUID, dict[str, Any]] | None = None,
    conflict_margin: float = 0.10,
) -> TableSelectionDecision:
    """Filter, aggregate, score, and select at most one authorized dataset."""
    signals = extract_query_signals(question)
    eff_core_terms = core_terms if core_terms is not None else extract_core_business_terms(question)
    filter_summary: dict[str, int] = dict(ds_filter_stats or {})

    grants = column_grants(user_ctx)
    # 1. Explicit anchor / ref / dataset_id / session constraint (respects hard permissions)
    if anchored_table or dataset_ref:
        branch = "explicit_anchored_table" if anchored_table else "explicit_dataset_ref"
        try:
            bundle = await resolve_dataset_bundle(
                session,
                user_ctx=user_ctx,
                datasource_id=datasource_id,
                dataset_ref=anchored_table or dataset_ref,
                domain_id=domain_obj.id if domain_obj else None,
                require_datasource_ready=False,
            )
            # A level-4 choice is a fresh authorization decision, never a trusted table name.
            visible = permitted_columns(bundle.dataset, grants.get(bundle.dataset.id, set()))
            chosen_schema = (
                clarification_selected
                and (anchored_table or dataset_ref) == str(bundle.dataset.id)
                and not _usable_evidence(
                    question,
                    [h for h in hits if h.dataset_id == bundle.dataset.id],
                    bundle.metrics,
                    {n.casefold() for n in visible} if user_ctx.scopes is not None else None,
                )
            )
            return TableSelectionDecision(
                branch=branch,
                arbitration=Arbitration(2, "confirmed_entity", "用户已确认目标实体。", [], True)
                if chosen_schema
                else None,
                selected_bundle=bundle,
                filtered_out_summary=filter_summary,
                signals=signals,
                notes=[f"已尊重显式指定的数据集/锚表: {bundle.dataset.code}"],
            )
        except AppError as exc:
            if not anchored_table or exc.code != "DATASET_NOT_FOUND":
                raise
            return TableSelectionDecision(
                branch="cold_start",
                selected_bundle=None,
                filtered_out_summary=filter_summary,
                signals=signals,
                notes=["显式锚表未命中已建模数据集，交由冷启动校验"],
            )

    if default_dataset_id is not None:
        branch = "session_dataset_id" if dataset_id_is_session else "explicit_dataset_id"
        bundle = await resolve_dataset_bundle(
            session,
            user_ctx=user_ctx,
            dataset_id=default_dataset_id,
            datasource_id=datasource_id,
            domain_id=domain_obj.id if domain_obj else None,
            require_datasource_ready=False,
        )
        return TableSelectionDecision(
            branch=branch,
            selected_bundle=bundle,
            filtered_out_summary=filter_summary,
            signals=signals,
            notes=[
                "沿用会话约束数据集" if dataset_id_is_session else "已尊重显式指定的 dataset_id"
            ],
        )

    # 2. Load all datasets & domains once to compute exact dataset-level pre-filter counts
    tenant = user_ctx.effective_tenant_id
    all_domains = {
        d.id: d for d in await session.scalars(select(Domain).where(Domain.tenant_id == tenant))
    }
    all_datasets = list(await session.scalars(select(Dataset).where(Dataset.tenant_id == tenant)))
    eligible_datasets: dict[uuid.UUID, Dataset] = {}
    ambiguous = await ambiguous_datasets(session, tenant)
    for ds in all_datasets:
        if ds.id in ambiguous:
            continue
        if not ds.is_active:
            filter_summary["inactive_dataset"] = filter_summary.get("inactive_dataset", 0) + 1
            continue
        dom = all_domains.get(ds.domain_id)
        if dom is None or not dom.is_active:
            filter_summary["inactive_domain"] = filter_summary.get("inactive_domain", 0) + 1
            continue
        if not user_ctx.dataset_allowed(ds.id, ds.domain_id):
            filter_summary["unauthorized_domain"] = filter_summary.get("unauthorized_domain", 0) + 1
            continue
        if domain_obj is not None and ds.domain_id != domain_obj.id:
            filter_summary["domain_mismatch"] = filter_summary.get("domain_mismatch", 0) + 1
            continue
        if datasource_id is not None and ds.datasource_id != datasource_id:
            filter_summary["datasource_mismatch"] = filter_summary.get("datasource_mismatch", 0) + 1
            continue
        if ds.datasource_id not in allowed_datasource_ids:
            filter_summary["inaccessible_datasource"] = (
                filter_summary.get("inaccessible_datasource", 0) + 1
            )
            continue
        eligible_datasets[ds.id] = ds

    # 3. Group recalled hits by eligible dataset_id (NEVER bias with domain-wide rules!)
    grouped_hits: dict[uuid.UUID, list[SemanticSearchHit]] = {}
    for h in hits:
        if h.dataset_id is None:
            continue
        if h.dataset_id not in eligible_datasets:
            continue
        grouped_hits.setdefault(h.dataset_id, []).append(h)

    for ds_id in open_entity_dataset_ids:
        if ds_id in eligible_datasets:
            grouped_hits.setdefault(ds_id, [])

    rows = catalog_rows or {}
    for did, row in rows.items():
        if did in eligible_datasets and row["covered_terms"]:
            grouped_hits.setdefault(did, [])
    candidate_ids = list(grouped_hits.keys())

    # 4. Preload metadata (dimensions/metrics/rules/goldens/source dialects) for candidate tables
    dims_by_ds: dict[uuid.UUID, list[Dimension]] = {}
    metrics_by_ds: dict[uuid.UUID, list[Metric]] = {}
    rules_by_ds: dict[uuid.UUID, list[BusinessRule]] = {}
    goldens_by_ds: dict[uuid.UUID, list[GoldenSQL]] = {}
    dialect_by_ds: dict[uuid.UUID, str] = {}
    if candidate_ids:
        cand_src_ids = {eligible_datasets[did].datasource_id for did in candidate_ids}
        cand_sources = {
            s.id: s
            for s in (
                await session.execute(
                    select(DataSource).where(
                        DataSource.tenant_id == tenant,
                        DataSource.id.in_(cand_src_ids),
                    )
                )
            ).scalars()
        }
        for did in candidate_ids:
            src_obj = cand_sources.get(eligible_datasets[did].datasource_id)
            dialect_by_ds[did] = normalize_dialect(src_obj.engine_type if src_obj else "postgres")
        for d in (
            await session.execute(
                select(Dimension).where(
                    Dimension.tenant_id == tenant,
                    Dimension.dataset_id.in_(candidate_ids),
                    Dimension.is_active.is_(True),
                )
            )
        ).scalars():
            dims_by_ds.setdefault(d.dataset_id, []).append(d)
        for m in (
            await session.execute(
                select(Metric).where(
                    Metric.tenant_id == tenant,
                    Metric.dataset_id.in_(candidate_ids),
                    Metric.is_active.is_(True),
                )
            )
        ).scalars():
            metrics_by_ds.setdefault(m.dataset_id, []).append(m)
    if candidate_ids and catalog_rows is None:
        for r in (
            await session.execute(
                select(BusinessRule).where(
                    BusinessRule.tenant_id == tenant,
                    BusinessRule.dataset_id.in_(candidate_ids),
                    BusinessRule.is_active.is_(True),
                )
            )
        ).scalars():
            if r.dataset_id is not None:
                rules_by_ds.setdefault(r.dataset_id, []).append(r)
        for g in (
            await session.execute(
                select(GoldenSQL).where(
                    GoldenSQL.tenant_id == tenant,
                    GoldenSQL.dataset_id.in_(candidate_ids),
                    GoldenSQL.is_verified.is_(True),
                )
            )
        ).scalars():
            goldens_by_ds.setdefault(g.dataset_id, []).append(g)

    # 5. Score every candidate table across all 6 explicit evidence dimensions
    # Missing evidence ALWAYS scores 0.0 (never inflated!).
    scored: list[CandidateScoreBreakdown] = []
    gated_out_candidates: list[dict[str, Any]] = []
    evidence: dict[uuid.UUID, set[str]] = {}
    for ds_id in candidate_ids:
        ds = eligible_datasets[ds_id]
        ds_hits = [
            h
            for h in grouped_hits[ds_id]
            if not _is_weak_vector_only_hit(h, reliable_vector_threshold)
        ]
        sensitive_cols: set[str] = set()
        for d in dims_by_ds.get(ds_id, []):
            if d.is_sensitive or d.no_egress:
                extracted = extract_column_names(d.column_expr)
                if extracted is None:
                    sensitive_cols.update(field_names(ds))
                else:
                    sensitive_cols.update(extracted)
        stage1_denied = (
            {c.casefold() for c in catalog_denied_columns_by_ds_id.get(ds_id, set())}
            if catalog_denied_columns_by_ds_id is not None
            else set()
        )
        raw_allowed = permitted_columns(ds, grants.get(ds_id, set()))
        if (
            catalog_allowed_columns_by_ds_id is not None
            and ds_id in catalog_allowed_columns_by_ds_id
        ):
            stage1_allowed_cf = {c.casefold() for c in catalog_allowed_columns_by_ds_id[ds_id]}
            source_pool = (
                permitted_columns(ds, set(fields(ds))) if user_ctx.scopes is None else raw_allowed
            )
            allowed = {
                c
                for c in source_pool
                if c.casefold() in stage1_allowed_cf
                and c.casefold() not in sensitive_cols
                and c.casefold() not in stage1_denied
            }
        else:
            allowed = {
                c
                for c in raw_allowed
                if c.casefold() not in sensitive_cols and c.casefold() not in stage1_denied
            }
        allowed_lower = {n.casefold() for n in allowed}
        ds_dims = [
            d
            for d in dims_by_ds.get(ds_id, [])
            if not (d.is_sensitive or d.no_egress)
            and (
                user_ctx.scopes is None
                or ((deps := extract_column_names(d.column_expr)) and deps <= allowed_lower)
            )
        ]
        col_texts = [t.casefold() for t in column_terms(ds.columns_json or [], allowed)]
        entry = (catalog_entries_by_ds_id or {}).get(ds_id)
        phys_names, phys_complete = physical_inventory(entry)
        inv_complete = (
            catalog_inventory_complete_by_ds_id[ds_id]
            if catalog_inventory_complete_by_ds_id is not None
            and ds_id in catalog_inventory_complete_by_ds_id
            else phys_complete
        )
        metric_allowed = (
            (authorized_names(ds, set()) - sensitive_cols - stage1_denied)
            if user_ctx.scopes is None
            else allowed_lower
        )
        denied_cols = (phys_names | field_names(ds) | sensitive_cols | stage1_denied) - (
            metric_allowed
        )
        denied_cols |= sensitive_cols | stage1_denied
        if catalog_corpora_by_ds_id is not None and ds_id in catalog_corpora_by_ds_id:
            entity_corpus = catalog_corpora_by_ds_id[ds_id]
        elif entry is not None:
            entity_corpus = build_catalog_entry_corpus(
                entry,
                dataset=ds,
                allowed_columns=allowed,
                denied_columns=denied_cols,
                inventory_complete=inv_complete,
            )
        else:
            entity_corpus = build_dataset_only_corpus(ds, allowed_columns=allowed)
        ds_dialect = dialect_by_ds.get(ds_id, "postgres")
        usable = {
            m.id: m
            for m in metrics_by_ds.get(ds_id, [])
            if usable_metric(m, metric_allowed, denied=denied_cols, dialect=ds_dialect)
        }
        for hit in ds_hits:
            if hit.match_source == "strong_asset":
                residual = hit.metadata.get("residual_terms") or []
                # Known local filter values are not competing business entities.
                if ds_id in open_entity_dataset_ids:
                    residual = [term for term in residual if not term.isascii()]
                if any(d.code == "region" or d.name == "大区" for d in ds_dims):
                    residual = [
                        term
                        for term in residual
                        if not re.fullmatch(
                            r"(?:华东|华南|华北|华中|东北|西北|西南)(?:区|地区)?", term
                        )
                    ]
                if residual and check_core_term_coverage(residual, entity_corpus)[1]:
                    hit.metadata["entity_conflict"] = True
        evidence[ds_id] = _usable_evidence(
            question,
            ds_hits,
            list(usable.values()),
            metric_allowed if user_ctx.scopes is not None else None,
            denied=denied_cols,
            dialect=ds_dialect,
        )

        m_hits = [h for h in ds_hits if h.entity_type == "metric" and h.id in usable]
        grouped_hits[ds_id] = [h for h in ds_hits if h.entity_type != "metric" or h.id in usable]
        d_hits = [h for h in ds_hits if h.entity_type == "dimension"]
        r_hits = [h for h in ds_hits if h.entity_type == "business_rule"]
        g_hits = [h for h in ds_hits if h.entity_type == "golden_sql"]
        t_hits = [h for h in ds_hits if h.entity_type == "dataset"]

        evidence_types: list[str] = []
        matched_items: list[dict[str, Any]] = []
        reasons: list[str] = []
        penalties: list[str] = []

        # Core business term coverage gate: block force-selecting an irrelevant modeled table
        # (e.g. selecting entity_case for "今年各地市的情报数" via weak vector noise alone).
        if catalog_rows is not None:
            catalog_row = rows.get(ds_id, {})
            covered_terms = catalog_row.get("covered_terms", [])
            missing_terms = catalog_row.get("missing_terms", eff_core_terms)
            cov_ratio = catalog_row.get("coverage_ratio", 0.0)
        else:
            cat_entry = (catalog_entries_by_ds_id or {}).get(ds_id)
            if catalog_corpora_by_ds_id is not None and ds_id in catalog_corpora_by_ds_id:
                corpus = catalog_corpora_by_ds_id[ds_id]
            elif cat_entry is not None:
                corpus = build_catalog_entry_corpus(
                    cat_entry,
                    dataset=ds,
                    allowed_columns=allowed,
                    denied_columns=denied_cols,
                    inventory_complete=inv_complete,
                )
            else:
                corpus = build_dataset_only_corpus(
                    ds,
                    allowed_columns=allowed,
                    metrics=list(usable.values()),
                    dimensions=ds_dims,
                    rules=rules_by_ds.get(ds_id),
                    goldens=goldens_by_ds.get(ds_id),
                )
            covered_terms, missing_terms, cov_ratio = check_core_term_coverage(
                eff_core_terms, corpus
            )
        channels = [h.metadata.get("channel_scores") or {} for h in (*m_hits, *t_hits, *g_hits)]
        max_non_dim_vec = max((float(ch.get("vector") or 0.0) for ch in channels), default=0.0)
        has_high_conf_core_signal = any(
            h.match_source == "strong_asset" for h in grouped_hits[ds_id]
        )
        if catalog_rows is None:
            # Legacy deployments without catalog synchronization still use local entity evidence.
            has_high_conf_core_signal |= (
                ds_id in open_entity_dataset_ids
                or any(
                    float(ch.get("keyword") or 0.0) >= 0.40 or float(ch.get("fuzzy") or 0.0) >= 0.45
                    for ch in channels
                )
                or max_non_dim_vec >= reliable_vector_threshold
            )
        if eff_core_terms and cov_ratio == 0.0 and not has_high_conf_core_signal:
            reason_msg = (
                f"核心业务词零覆盖（未覆盖: {', '.join(missing_terms)}）且缺乏高置信语义证据"
            )
            gated_out_candidates.append(
                {
                    "dataset_id": str(ds.id),
                    "code": ds.code,
                    "name": ds.name,
                    "covered_terms": covered_terms,
                    "missing_terms": missing_terms,
                    "coverage_ratio": cov_ratio,
                    "max_metric_or_table_vector": round(max_non_dim_vec, 4),
                    "reason": reason_msg,
                }
            )
            continue

        # (a) Metric score: 0.0 if no reliable metric hit.
        # Ignore weak trigram-only noise AND weak vector-only noise so missing metric evidence
        # never inflates breadth, certified rerank, or authority bonuses.
        metric_score = 0.0
        has_certified_metric_hit = False
        reliable_m_hits = [
            h
            for h in m_hits
            if not (h.metadata.get("match_reason") == "trigram" and h.score < 0.40)
            and not _is_weak_vector_only_hit(h, reliable_vector_threshold)
        ]
        if reliable_m_hits:
            m_sorted = sorted(reliable_m_hits, key=lambda x: x.score, reverse=True)
            top_m = m_sorted[0].score
            # Small breadth credit for covering multiple distinct metrics (capped at +0.15)
            breadth = min(0.15, 0.075 * max(0, len(evidence[ds_id]) - 1))
            metric_score = min(1.0, top_m + breadth)
            evidence_types.append("metric")
            has_certified_metric_hit = any(
                h.metadata.get("status") == "certified" for h in m_sorted
            )
            best_m = m_sorted[0]
            reasons.append(
                "命中指标"
                + ("（已认证）" if best_m.metadata.get("status") == "certified" else "")
                + f" ({best_m.score:.2f})"
            )
            for h in m_sorted[:3]:
                matched_items.append(
                    {
                        "type": "metric",
                        "code": h.code or "",
                        "name": h.name,
                        "score": round(h.score, 4),
                        "status": str(h.metadata.get("status") or ""),
                        **_matched_evidence_meta(h),
                    }
                )
        elif signals.has_metric_intent:
            penalties.append("未命中相关指标定义")

        # (b) Dimension / filter / open-entity score: 0.0 if no evidence
        dim_score = 0.0
        has_open_entity = ds_id in open_entity_dataset_ids
        if d_hits:
            d_sorted = sorted(d_hits, key=lambda x: x.score, reverse=True)
            dim_score = max(dim_score, min(1.0, d_sorted[0].score))
            evidence_types.append("dimension")
            reasons.append(f"命中已授权维度 ({d_sorted[0].score:.2f})")
            for h in d_sorted[:3]:
                matched_items.append(
                    {
                        "type": "dimension",
                        "code": h.code or "",
                        "name": h.name if not h.metadata.get("is_sensitive") else "[敏感维度]",
                        "score": round(h.score, 4),
                        **_matched_evidence_meta(h),
                    }
                )
        if has_open_entity:
            # High-confidence local open-entity index match
            dim_score = max(dim_score, 0.92)
            evidence_types.append("open_entity")
            reasons.append("命中本地实体索引（已脱敏）")
            matched_items.append(
                {"type": "open_entity", "code": "", "name": "本地实体匹配", "score": 0.92}
            )
        if signals.dimension_cues:
            matched_cues = sum(
                _cue_matches_dataset(cue, ds_dims, col_texts) for cue in signals.dimension_cues
            )
            if matched_cues > 0:
                cue_cov = matched_cues / len(signals.dimension_cues)
                dim_score = max(dim_score, min(1.0, 0.72 * cue_cov + 0.28 * dim_score))
                if "dimension_cue" not in evidence_types:
                    evidence_types.append("dimension_cue")
                reasons.append(f"维度/筛选覆盖 {matched_cues}/{len(signals.dimension_cues)}")
            elif not d_hits and not has_open_entity:
                penalties.append("未覆盖分组/筛选线索")

        # (c) Time coverage score: 0.0 when no time intent OR no time field
        time_dims = [d for d in ds_dims if d.is_time_dimension or d.value_mode == "time"]
        has_time_field = bool(
            ds.default_time_column
            and (user_ctx.scopes is None or ds.default_time_column in allowed)
        ) or bool(time_dims)
        time_score = 0.0
        gran_score, gran_compat, gran_reasons, gran_penalties = _evaluate_granularity(
            requested_grain=signals.requested_granularity,
            has_time_field=has_time_field,
            time_dims=time_dims,
        )
        reasons.extend(gran_reasons)
        penalties.extend(gran_penalties)

        if signals.has_time_intent:
            if not has_time_field:
                time_score = 0.0
                penalties.append("查询含时间条件但数据集缺少时间字段")
            elif gran_compat is False:
                time_score = 0.15
            else:
                time_hit_best = max(
                    (h.score for h in d_hits if h.metadata.get("is_time_dimension")),
                    default=0.0,
                )
                time_score = (
                    0.65
                    + (0.20 if time_hit_best > 0 else 0.0)
                    + (0.15 if gran_compat is True else 0.0)
                )
                evidence_types.append("time")
                reasons.append("具备已授权时间字段")

        # (d) Business semantic score (dataset + table-specific golden SQL + rule)
        semantic_score = 0.0
        has_valid_golden_hit = False
        if t_hits:
            best_t = max(t_hits, key=lambda x: x.score)
            semantic_score = max(semantic_score, best_t.score)
            evidence_types.append("dataset")
            reasons.append(f"表语义匹配 ({best_t.score:.2f})")
            matched_items.append(
                {
                    "type": "dataset",
                    "code": best_t.code or "",
                    "name": best_t.name,
                    "score": round(best_t.score, 4),
                    **_matched_evidence_meta(best_t),
                }
            )
        if g_hits:
            best_g = max(g_hits, key=lambda x: x.score)
            has_spec = bool(best_g.metadata.get("has_spec_json"))
            has_valid_golden_hit = has_spec
            g_weighted = best_g.score * (1.0 if has_spec else 0.6)
            semantic_score = max(semantic_score, g_weighted)
            evidence_types.append("golden_sql")
            reasons.append(
                f"命中已验证标准问答 ({best_g.score:.2f}"
                + ("，含结构化 spec" if has_spec else "，缺 spec_json")
                + ")"
            )
            matched_items.append(
                {
                    "type": "golden_sql",
                    "code": best_g.code or "",
                    "name": _truncate(best_g.name, 40),
                    "score": round(best_g.score, 4),
                    **_matched_evidence_meta(best_g),
                }
            )
        if r_hits:
            best_r = max(r_hits, key=lambda x: x.score)
            semantic_score = max(semantic_score, best_r.score * 0.75)
            evidence_types.append("table_rule")
            reasons.append(f"命中表级规则 ({best_r.score:.2f})")

        # (e) Authority score: STRICTLY 0.0 unless backed by matched authority evidence!
        # Never award points merely for having unrelated rule rows on the table.
        base_relevance = metric_score + dim_score + time_score + semantic_score
        authority_score = 0.0
        if base_relevance > 0:
            if has_certified_metric_hit:
                authority_score += 0.45
                reasons.append("权威加分：命中已认证指标")
            if has_valid_golden_hit:
                authority_score += 0.35
                reasons.append("权威加分：命中含结构化 spec 的已验证标准问答")
            if r_hits:
                authority_score += 0.20
                reasons.append("权威加分：命中表级业务规则")
            authority_score = min(1.0, authority_score)

        # (f) Weighted total
        scores_map = {
            "metric": metric_score,
            "dimension_filter": dim_score,
            "time": time_score,
            "granularity": gran_score,
            "semantic": semantic_score,
            "authority": authority_score,
        }
        total = sum(SCORE_WEIGHTS[k] * scores_map[k] for k in SCORE_WEIGHTS)
        if gran_compat is False:
            # Explicit grain mismatch penalizes total slightly so compatible table wins
            total *= 0.85

        scored.append(
            CandidateScoreBreakdown(
                dataset_id=ds.id,
                code=ds.code,
                name=ds.name,
                domain_id=ds.domain_id,
                datasource_id=ds.datasource_id,
                source_table=ds.source_table,
                total_score=round(total, 4),
                scores=scores_map,
                evidence_types=evidence_types,
                matched_items=matched_items,
                reasons=reasons,
                elimination_reasons=penalties,
                granularity_compatible=gran_compat,
                has_time_field=has_time_field,
            )
        )

    scored.sort(key=lambda c: (-c.total_score, -len(c.evidence_types), c.code))

    # 6. Decision logic: competing tie / reliable winner / unique fallback / cold-start
    unmodeled_list = list(catalog_unmodeled_matches or [])
    arbitration = _arbitrate(scored, catalog_rows, grouped_hits, conflict_margin, evidence)
    if arbitration:
        for candidate in scored:
            if candidate not in arbitration.contenders:
                candidate.elimination_reasons.insert(0, arbitration.reason)
        if arbitration.level == 4:
            for candidate in arbitration.contenders:
                candidate.status = "tied_candidate"
            return TableSelectionDecision(
                branch="clarification_competing",
                arbitration=arbitration,
                candidates=scored,
                signals=signals,
                filtered_out_summary=filter_summary,
                core_terms=eff_core_terms,
                clarification_reason=arbitration.reason,
                clarification=ClarificationEvent(
                    question=arbitration.reason + "请选择查询范围或口径：",
                    options=[
                        ClarificationOption(
                            label=f"{index} · {_choice_label(c, grouped_hits[c.dataset_id])}",
                            value=str(c.dataset_id),
                            anchored_table=str(c.dataset_id),
                            datasource_id=str(c.datasource_id),
                        )
                        for index, c in enumerate(arbitration.contenders, 1)
                    ],
                ),
            )
        picked_candidate = arbitration.contenders[0]
        picked_candidate.reasons.insert(0, arbitration.reason)
        scored.remove(picked_candidate)
        scored.insert(0, picked_candidate)
    elif not scored or scored[0].total_score < _MIN_SELECT_SCORE:
        if scored:
            for c in scored:
                c.status = "eliminated"
                c.elimination_reasons.append(
                    f"综合评分低于可靠选表阈值 ({c.total_score:.3f} < {_MIN_SELECT_SCORE:.2f})"
                )
        # When core business terms were explicitly missing on ALL modeled datasets, never
        # silently fall back via unique_default_fallback!
        if gated_out_candidates and not scored:
            if unmodeled_list and allow_unmodeled_fallback:
                return TableSelectionDecision(
                    branch="cold_start_catalog",
                    selected_bundle=None,
                    candidates=scored,
                    filtered_out_summary=filter_summary,
                    signals=signals,
                    notes=["已建模表对核心业务词零覆盖，转入未建模物理表冷启动"],
                    core_terms=eff_core_terms,
                    gated_out_candidates=gated_out_candidates,
                    unmodeled_matches=unmodeled_list,
                )
            if not allow_unmodeled_fallback:
                clar_opts = [
                    ClarificationOption(
                        label=f"{index} · {business_label(d.name, d.code, d.source_table)}",
                        value=str(d.id),
                        anchored_table=str(d.id),
                        datasource_id=str(d.datasource_id),
                    )
                    for index, d in enumerate(list(eligible_datasets.values())[:4], 1)
                ]
                clar = (
                    ClarificationEvent(
                        question="当前已建模范围未覆盖核心实体，请确认要查询的数据集。",
                        options=clar_opts,
                    )
                    if clar_opts
                    else None
                )
                return TableSelectionDecision(
                    branch="clarification_scope",
                    selected_bundle=None,
                    candidates=scored,
                    filtered_out_summary=filter_summary,
                    signals=signals,
                    clarification=clar,
                    clarification_reason=("已建模表未覆盖核心业务词且未开放未建模查询"),
                    notes=["已阻止误选无关已建模表，返回可问范围澄清"],
                    core_terms=eff_core_terms,
                    gated_out_candidates=gated_out_candidates,
                    unmodeled_matches=unmodeled_list,
                )
            return TableSelectionDecision(
                branch="no_match",
                selected_bundle=None,
                candidates=scored,
                filtered_out_summary=filter_summary,
                signals=signals,
                notes=["已建模表对核心业务词零覆盖，已阻止硬选并交由冷启动校验"],
                core_terms=eff_core_terms,
                gated_out_candidates=gated_out_candidates,
                unmodeled_matches=unmodeled_list,
            )
        if allow_unique_default and len(eligible_datasets) == 1 and not gated_out_candidates:
            only_ds = next(iter(eligible_datasets.values()))
            bundle = await resolve_dataset_bundle(
                session,
                user_ctx=user_ctx,
                dataset_id=only_ds.id,
                require_datasource_ready=False,
            )
            return TableSelectionDecision(
                branch="unique_default_fallback",
                selected_bundle=bundle,
                candidates=scored,
                filtered_out_summary=filter_summary,
                signals=signals,
                notes=["未达到综合评分阈值，回退至当前作用域内唯一授权数据集"],
                core_terms=eff_core_terms,
                gated_out_candidates=gated_out_candidates,
                unmodeled_matches=unmodeled_list,
            )
        return TableSelectionDecision(
            branch="cold_start" if not scored else "no_match",
            selected_bundle=None,
            candidates=scored,
            filtered_out_summary=filter_summary,
            signals=signals,
            notes=["无高置信建模表命中，保留冷启动或澄清降级流程"],
            core_terms=eff_core_terms,
            gated_out_candidates=gated_out_candidates,
            unmodeled_matches=unmodeled_list,
        )

    # Check close-score candidates: optional bounded LLM assist for complex & compliant cases ONLY
    llm_assist = LLMAssistTrace()
    effective_llm_margin = max(_TIE_MARGIN, llm_assist_margin)
    if (
        arbitration is None
        and len(scored) >= 2
        and scored[1].total_score >= _MIN_SELECT_SCORE
        and not clarification_selected
    ):
        score_gap = scored[0].total_score - scored[1].total_score
        if score_gap <= effective_llm_margin:
            top_pool = [
                c
                for c in scored[: max(2, llm_assist_max_candidates)]
                if c.total_score >= max(_MIN_SELECT_SCORE, llm_assist_min_score)
                and (scored[0].total_score - c.total_score) <= effective_llm_margin
            ]
            is_complex, complexity_reason = is_complex_selection_query(question, signals, top_pool)
            if not llm_assist_enabled or llm_selector_callback is None:
                llm_assist.skipped_reason = "llm_selector_disabled_or_unavailable"
            elif not is_complex:
                llm_assist.skipped_reason = complexity_reason
            elif any(c.dataset_id in open_entity_dataset_ids for c in top_pool):
                llm_assist.skipped_reason = "open_entity_present"
            elif domain_obj is not None and domain_obj.no_egress:
                llm_assist.skipped_reason = "no_egress_domain"
            else:
                # Verify NONE of the competing candidates or their domains/datasources forbid egress
                ds_ids_pool = {c.datasource_id for c in top_pool}
                dsource_map = {
                    ds_row.id: ds_row
                    for ds_row in (
                        await session.execute(
                            select(DataSource).where(DataSource.id.in_(ds_ids_pool))
                        )
                    ).scalars()
                }
                any_no_egress = False
                dlp_candidates: list[str] = []
                for c in top_pool:
                    ds_obj = eligible_datasets[c.dataset_id]
                    dom_obj = all_domains.get(ds_obj.domain_id)
                    src_obj = dsource_map.get(ds_obj.datasource_id)
                    if (
                        ds_obj.no_egress
                        or (dom_obj is not None and dom_obj.no_egress)
                        or (
                            src_obj is not None
                            and (src_obj.connection_meta_json or {}).get("no_egress")
                        )
                    ):
                        any_no_egress = True
                        break
                    dlp_candidates.append(ds_obj.egress_dlp_level or "L1")
                    if dom_obj is not None and dom_obj.egress_dlp_level:
                        dlp_candidates.append(dom_obj.egress_dlp_level)
                    if src_obj is not None:
                        src_lv = (src_obj.connection_meta_json or {}).get("egress_dlp_level")
                        if isinstance(src_lv, str) and src_lv in _LEVEL_ORDER:
                            dlp_candidates.append(src_lv)
                if any_no_egress:
                    llm_assist.skipped_reason = "no_egress_candidate"
                else:
                    # Schema-only compliant candidate summaries (zero rows; sensitive/CLS stripped)
                    cls_restricted_by_ds = await restricted_columns_by_dataset(
                        session,
                        tenant_id=user_ctx.effective_tenant_id,
                        dataset_ids=[c.dataset_id for c in top_pool],
                    )
                    cand_summaries: list[dict[str, Any]] = []
                    for c in top_pool:
                        ds_obj = eligible_datasets[c.dataset_id]
                        restricted_c = cls_restricted_by_ds.get(c.dataset_id, set())
                        safe_cols = [
                            {
                                "name": str(col["name"]),
                                "type": str(col.get("type") or col.get("data_type") or "unknown"),
                                "comment": str(col.get("comment") or col.get("description") or ""),
                            }
                            for col in (ds_obj.columns_json or [])[:30]
                            if isinstance(col, dict)
                            and col.get("name")
                            and (
                                user_ctx.scopes is None
                                or col["name"] in grants.get(c.dataset_id, set())
                            )
                            and str(col["name"]).casefold() not in restricted_c
                            and str(col.get("role") or "").strip().lower() not in _PII_COL_ROLES
                        ]
                        time_dims_c = [
                            {
                                "code": d.code,
                                "default_granularity": d.default_time_granularity,
                                "allowed_granularities": list(d.allowed_granularities_json or []),
                            }
                            for d in dims_by_ds.get(c.dataset_id, [])
                            if d.is_active
                            and (d.is_time_dimension or d.value_mode == "time")
                            and not d.no_egress
                            and not d.is_sensitive
                        ]
                        cand_summaries.append(
                            {
                                "code": c.code,
                                "name": c.name,
                                "description": ds_obj.description[:240],
                                "default_time_column": ds_obj.default_time_column,
                                "time_dimensions": time_dims_c,
                                "columns": safe_cols,
                                "rule_score": round(c.total_score, 4),
                                "evidence_types": list(c.evidence_types),
                                "matched_items": [
                                    {
                                        "type": it.get("type"),
                                        "code": it.get("code"),
                                        "name": it.get("name"),
                                        "score": it.get("score"),
                                    }
                                    for it in c.matched_items[:6]
                                    if it.get("type") != "open_entity"
                                ],
                                "granularity_compatible": c.granularity_compatible,
                            }
                        )
                    allowed_code_map = {c.code.casefold(): c for c in top_pool}
                    llm_assist.triggered = True
                    llm_assist.trigger_reason = (
                        f"complex_close_score:{complexity_reason}:gap={score_gap:.3f}"
                    )
                    llm_assist.allowed_candidates = [c.code for c in top_pool]
                    eff_dlp = min(
                        (lv for lv in dlp_candidates if lv in _LEVEL_ORDER),
                        key=lambda lv: _LEVEL_ORDER[lv],
                        default="L1",
                    )
                    ref_tables = [c.source_table for c in top_pool]
                    cand_dom_ids = list({c.domain_id for c in top_pool})
                    cand_ds_ids = [c.dataset_id for c in top_pool]
                    llm_out, err_code, err_msg = await llm_selector_callback(
                        cand_summaries,
                        signals.to_dict(),
                        ref_tables,
                        eff_dlp,
                        cand_dom_ids,
                        cand_ds_ids,
                    )
                    if llm_out is None:
                        llm_assist.validation_passed = False
                        llm_assist.rejected_reason = err_code or "llm_selector_failed"
                        if err_msg:
                            llm_assist.reason = _truncate(err_msg, 120)
                    else:
                        llm_assist.decision = llm_out.decision
                        llm_assist.confidence = llm_out.confidence
                        llm_assist.reason = llm_out.reason
                        picked_raw = (llm_out.selected_dataset_code or "").strip()
                        if llm_out.decision == "clarify":
                            llm_assist.validation_passed = True
                            llm_assist.rejected_reason = "llm_requested_clarification"
                        elif not picked_raw or picked_raw.casefold() not in allowed_code_map:
                            llm_assist.validation_passed = False
                            llm_assist.rejected_reason = "candidate_out_of_scope"
                        elif llm_out.confidence < llm_assist_min_confidence:
                            llm_assist.validation_passed = False
                            llm_assist.rejected_reason = (
                                f"low_confidence({llm_out.confidence:.2f}"
                                f"<{llm_assist_min_confidence:.2f})"
                            )
                        else:
                            picked = allowed_code_map[picked_raw.casefold()]
                            llm_assist.validation_passed = True
                            llm_assist.selected_code = picked.code
                            picked.status = "selected"
                            picked.reasons.append(
                                f"受限 LLM 辅助选表确认（confidence={llm_out.confidence:.2f}）"
                            )
                            for c in scored:
                                if c.dataset_id != picked.dataset_id:
                                    c.status = "eliminated"
                                    c.elimination_reasons.insert(
                                        0, f"受限 LLM 辅助选表选择 {picked.code}"
                                    )
                            bundle = await resolve_dataset_bundle(
                                session,
                                user_ctx=user_ctx,
                                dataset_id=picked.dataset_id,
                                datasource_id=datasource_id,
                                require_datasource_ready=False,
                            )
                            # Intra-table metric caliber ambiguity STILL clarifies!
                            winner_m_hits = [
                                h
                                for h in grouped_hits.get(picked.dataset_id, [])
                                if h.entity_type == "metric"
                            ]
                            conflict = _detect_metric_conflict(
                                question=question,
                                metric_hits=winner_m_hits,
                                metrics=bundle.metrics,
                                dialect=bundle.dialect,
                            )
                            if conflict is not None:
                                m1, m2 = conflict
                                clar = metric_clarification(bundle, conflict)
                                return TableSelectionDecision(
                                    branch="clarification_metric_conflict",
                                    selected_bundle=bundle,
                                    candidates=scored,
                                    filtered_out_summary=filter_summary,
                                    signals=signals,
                                    clarification=clar,
                                    clarification_reason=f"指标口径冲突: {m1.code} vs {m2.code}",
                                    notes=[
                                        f"受限 LLM 辅助选定 {picked.code}，但存在指标口径冲突需澄清"
                                    ],
                                    llm_assist=llm_assist,
                                )
                            return TableSelectionDecision(
                                branch="llm_assisted_selection",
                                selected_bundle=bundle,
                                candidates=scored,
                                filtered_out_summary=filter_summary,
                                signals=signals,
                                notes=[
                                    f"复杂近分合规候选经受限 LLM 辅助选定 {picked.code} "
                                    f"(confidence={llm_out.confidence:.2f})"
                                ],
                                llm_assist=llm_assist,
                            )

    # Check competing top candidates
    force_clarify_after_llm = llm_assist.triggered and llm_assist.rejected_reason in {
        "llm_requested_clarification",
        "candidate_out_of_scope",
    }
    if (
        arbitration is None
        and len(scored) >= 2
        and scored[1].total_score >= _MIN_SELECT_SCORE
        and (
            (scored[0].total_score - scored[1].total_score) <= _TIE_MARGIN
            or force_clarify_after_llm
        )
        and not clarification_selected
    ):
        clar_margin = effective_llm_margin if force_clarify_after_llm else _TIE_MARGIN
        top_tied = [
            c
            for c in scored[:3]
            if c.total_score >= _MIN_SELECT_SCORE
            and (scored[0].total_score - c.total_score) <= clar_margin
        ]
        for c in scored:
            if c in top_tied:
                c.status = "tied_candidate"
                c.elimination_reasons.append("与第一候选综合分接近，需用户确认")
            else:
                c.status = "eliminated"
                c.elimination_reasons.append(
                    f"综合分落后 ({c.total_score:.3f} < {scored[0].total_score:.3f})"
                )
        clar = ClarificationEvent(
            question="检测到多个综合相关性相近的数据集，请选择要分析的目标数据集：",
            options=[
                ClarificationOption(
                    label=f"{index} · {business_label(c.name, c.code, c.source_table)}",
                    value=str(c.dataset_id),
                    anchored_table=str(c.dataset_id),
                    datasource_id=str(c.datasource_id),
                )
                for index, c in enumerate(top_tied, 1)
            ],
        )
        return TableSelectionDecision(
            branch="clarification_competing",
            selected_bundle=None,
            candidates=scored,
            filtered_out_summary=filter_summary,
            signals=signals,
            clarification=clar,
            clarification_reason=(
                f"Top 候选综合分差 {scored[0].total_score - scored[1].total_score:.3f} "
                f"<= 阈值 {_TIE_MARGIN:.2f}"
                if not force_clarify_after_llm
                else f"受限 LLM 辅助选表未决 ({llm_assist.rejected_reason})，转人工澄清"
            ),
            notes=["多候选表综合分接近，已触发澄清卡片"],
            llm_assist=llm_assist,
        )

    # Winner selected! Record elimination reasons for all remaining candidates.
    winner = scored[0]
    winner.status = "selected"
    if not arbitration:
        for c in scored[1:]:
            c.status = "eliminated"
            c.elimination_reasons.insert(
                0,
                f"综合分低于入选表 {winner.code} ({c.total_score:.3f} < {winner.total_score:.3f})",
            )
    bundle = await resolve_dataset_bundle(
        session,
        user_ctx=user_ctx,
        dataset_id=winner.dataset_id,
        datasource_id=datasource_id,
        require_datasource_ready=False,
    )

    # Check intra-table metric caliber conflict (generic, non-hardcoded)
    # A generic confirmation flag cannot resolve two distinct metric formulas.
    if not (arbitration and arbitration.modeled_fallback):
        winner_m_hits = [
            h for h in grouped_hits.get(winner.dataset_id, []) if h.entity_type == "metric"
        ]
        conflict = _detect_metric_conflict(
            question=question,
            metric_hits=winner_m_hits,
            metrics=bundle.metrics,
            dialect=bundle.dialect,
        )
        if conflict is not None:
            m1, m2 = conflict
            clar = metric_clarification(bundle, conflict)
            return TableSelectionDecision(
                branch="clarification_metric_conflict",
                arbitration=arbitration,
                selected_bundle=bundle,
                candidates=scored,
                filtered_out_summary=filter_summary,
                signals=signals,
                clarification=clar,
                clarification_reason=f"指标口径冲突: {m1.code} vs {m2.code}",
                notes=[f"已选中数据集 {winner.code}，但存在指标口径冲突需澄清"],
                llm_assist=llm_assist,
            )

    return TableSelectionDecision(
        branch="modeled_fallback"
        if arbitration and arbitration.modeled_fallback
        else "scored_selection",
        arbitration=arbitration,
        selected_bundle=bundle,
        candidates=scored,
        filtered_out_summary=filter_summary,
        signals=signals,
        notes=[
            arbitration.reason
            if arbitration
            else f"多维综合评分选定 {winner.code} (total={winner.total_score:.3f})"
        ],
        llm_assist=llm_assist,
        core_terms=eff_core_terms,
        gated_out_candidates=gated_out_candidates,
        unmodeled_matches=unmodeled_list,
    )
