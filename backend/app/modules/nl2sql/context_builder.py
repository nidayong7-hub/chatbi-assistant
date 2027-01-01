"""Online planner context filtering, dependency retention, and Golden SQL validation."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

import sqlglot
from pydantic import ValidationError
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

from app.db.models.semantic import BusinessRule, Dataset, Dimension, GoldenSQL, Metric
from app.modules.catalog_policy import (
    authorized_names,
    field_names,
    metric_key,
    python_dependencies,
    safe_text,
    valid_stars,
)
from app.modules.nl2sql.contracts import SemanticQuerySpec
from app.modules.query_guard.columns import check_allowed_columns
from app.modules.query_guard.errors import QueryGuardError
from app.modules.query_guard.rules import (
    BLOCKED_SYSTEM_SCHEMAS,
    normalize_dialect,
)
from app.modules.semantic.retrieval import _keyword_score_detail
from app.modules.semantic.schemas import SemanticSearchHit

_MAX_METRICS_BUDGET = 10
_MAX_DIMENSIONS_BUDGET = 12
_MAX_COLUMNS_TRACK1_BUDGET = 28
_MAX_COLUMNS_TRACK2_BUDGET = 40
_MAX_GOLDEN_EXAMPLES = 3
_MIN_GOLDEN_RELEVANCE = 0.15
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass
class ContextDecisionItem:
    asset_type: str
    code: str
    name: str
    included: bool
    reason: str
    score: float | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": self.asset_type,
            "code": self.code,
            "name": self.name,
            "reason": self.reason,
        }
        if self.score is not None:
            out["score"] = round(self.score, 4)
        return out


@dataclass
class PlannerContext:
    """Filtered, validated, dependency-complete context for Track 1 / Track 2 planning."""

    mode: Literal["track1", "track2"]
    metrics: list[Metric] = field(default_factory=list)
    dimensions: list[Dimension] = field(default_factory=list)
    columns: list[dict[str, str]] = field(default_factory=list)
    rules: list[BusinessRule] = field(default_factory=list)
    golden_examples: list[dict[str, Any]] = field(default_factory=list)
    included: list[ContextDecisionItem] = field(default_factory=list)
    excluded: list[ContextDecisionItem] = field(default_factory=list)
    summary_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    inventory_complete: bool = True

    def to_trace_input(
        self, *, question_len: int, no_egress: bool, dlp_level: str
    ) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "question_length": question_len,
            "no_egress": no_egress,
            "dlp_level": dlp_level,
            "before_counts": {k: v["before"] for k, v in self.summary_counts.items()},
        }

    def to_trace_output(self) -> dict[str, Any]:
        def _group(items: list[ContextDecisionItem]) -> dict[str, list[dict[str, Any]]]:
            grouped: dict[str, list[dict[str, Any]]] = {}
            for item in items:
                grouped.setdefault(item.asset_type, []).append(item.to_dict())
            return grouped

        return {
            "mode": self.mode,
            "summary_counts": self.summary_counts,
            "included": _group(self.included),
            "excluded": _group(self.excluded),
        }


def _extract_sql_columns(sql_expr: str | None, dialect: str) -> set[str]:
    if not sql_expr or not sql_expr.strip():
        return set()
    try:
        node = sqlglot.parse_one(sql_expr.strip(), read=dialect)
        return {c.name.casefold() for c in node.find_all(exp.Column) if c.name}
    except (ParseError, TokenError, ValueError):
        return {m.casefold() for m in _IDENT_RE.findall(sql_expr)}


def _dim_identifiers(dim: Dimension) -> set[str]:
    ids = {dim.code.casefold()}
    col_expr = dim.column_expr or ""
    ids.update(t.casefold() for t in re.findall(r"\w+", col_expr))
    return ids


def _dataset_aliases(dataset: Dataset) -> set[str]:
    aliases: set[str] = set()
    code = (getattr(dataset, "code", None) or "").strip().casefold()
    table = (getattr(dataset, "source_table", None) or "").strip().casefold()
    schema = (getattr(dataset, "source_schema", None) or "").strip().casefold()
    if code:
        aliases.add(code)
    if table:
        aliases.add(table)
    if schema and table:
        aliases.add(f"{schema}.{table}")
    return aliases


def _is_golden_status_eligible(g: GoldenSQL) -> bool:
    if not getattr(g, "is_verified", False):
        return False
    status = str(getattr(g, "status", "verified") or "verified").casefold()
    return status not in {"draft", "pending_review", "deprecated", "rejected"}


def _validate_track1_golden(
    g: GoldenSQL,
    *,
    dataset: Dataset,
    metrics_by_code: dict[str, Metric],
    dims_by_code: dict[str, Dimension],
    allowed_col_names: set[str],
    restricted: set[str],
    sensitive_dim_keys: set[str],
    protected_filter_keys: set[str],
    require_verified: bool = True,
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate structured GoldenSQL spec_json strictly BEFORE Top-K slicing."""
    if require_verified:
        if not getattr(g, "is_verified", False):
            return None, "unverified"
        if not _is_golden_status_eligible(g):
            return None, "ineligible_status"

    ds_id = getattr(dataset, "id", None)
    g_ds_id = getattr(g, "dataset_id", None)
    if ds_id is not None and g_ds_id is not None and g_ds_id != ds_id:
        return None, "wrong_dataset"

    raw_spec = getattr(g, "spec_json", None)
    if not isinstance(raw_spec, dict) or not raw_spec:
        return None, "missing_spec_json"

    try:
        spec = SemanticQuerySpec.model_validate(raw_spec)
    except ValidationError:
        return None, "invalid_spec_schema"

    aliases = _dataset_aliases(dataset)
    if aliases and spec.dataset.strip().casefold() not in aliases:
        return None, "dataset_mismatch"

    # Check every metric is active, non-no_egress, and not an uncertified python metric
    for m_ref in spec.metrics:
        key = m_ref.strip().casefold()
        bare = key.split(".")[-1]
        m_obj = metrics_by_code.get(key) or metrics_by_code.get(bare)
        if m_obj is None:
            if allowed_col_names and bare not in allowed_col_names:
                return None, "unknown_metric"
            if bare in restricted:
                return None, "restricted_or_no_egress_field"
        else:
            if not m_obj.is_active or m_obj.no_egress:
                return None, "ineligible_metric"
            if m_obj.compute_mode == "python" and m_obj.status != "certified":
                return None, "ineligible_metric"

    # Check dimensions / filters / time_range / order_by for safety & no_egress
    check_fields: list[str] = list(spec.dimensions)
    if spec.time_range is not None:
        check_fields.append(spec.time_range.column)
    check_fields.extend(f.field for f in spec.filters)
    check_fields.extend(o.field for o in spec.order_by)

    metric_keys = {k for k in metrics_by_code}
    for f_name in check_fields:
        key = f_name.strip().casefold()
        bare = key.split(".")[-1]
        # Allow order_by referencing metric or derived metric_yoy/_mom/_share
        base_metric = re.sub(r"_(yoy|mom|share)$", "", bare)
        if bare in restricted or base_metric in restricted:
            return None, "restricted_or_no_egress_field"
        if bare in sensitive_dim_keys:
            return None, "restricted_or_no_egress_field"
        d_obj = dims_by_code.get(key) or dims_by_code.get(bare)
        if d_obj is not None:
            if not d_obj.is_active or d_obj.no_egress or d_obj.is_sensitive:
                return None, "restricted_or_no_egress_field"
            if restricted & _dim_identifiers(d_obj):
                return None, "restricted_or_no_egress_field"
        elif (
            bare not in metric_keys
            and base_metric not in metric_keys
            and allowed_col_names
            and bare not in allowed_col_names
        ):
            return None, "unknown_field"

    # Guard against leaking open-entity or large-enum filter literals in golden specs
    for flt in spec.filters:
        f_key = flt.field.strip().casefold().split(".")[-1]
        if f_key in protected_filter_keys:
            return None, "protected_filter_literal"

    return spec.model_dump(mode="json", exclude_none=True), None


def _validate_track2_golden(
    g: GoldenSQL,
    *,
    dataset: Dataset,
    dialect: str,
    restricted: set[str],
    sensitive_cols: set[str],
    require_verified: bool = True,
) -> tuple[str | None, str | None]:
    """Strictly validate Track 2 golden SQL before slicing so arbitrary SQL is never injected."""
    if require_verified:
        if not getattr(g, "is_verified", False):
            return None, "unverified"
        if not _is_golden_status_eligible(g):
            return None, "ineligible_status"

    ds_id = getattr(dataset, "id", None)
    g_ds_id = getattr(g, "dataset_id", None)
    if ds_id is not None and g_ds_id is not None and g_ds_id != ds_id:
        return None, "wrong_dataset"

    sql_text = (getattr(g, "sql_text", None) or "").strip()
    if not sql_text:
        return None, "empty_sql"

    dialect = normalize_dialect(dialect)
    try:
        statements = sqlglot.parse(sql_text, read=dialect)
    except (ParseError, TokenError, ValueError):
        return None, "invalid_sql_syntax"

    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        return None, "multi_statement"

    stmt = statements[0]
    if not isinstance(stmt, exp.Select):
        return None, "non_select_sql"
    if stmt.find(exp.Into) is not None or stmt.find(exp.Lock) is not None:
        return None, "non_select_sql"
    if stmt.find(exp.Join) is not None:
        return None, "join_not_allowed"
    if not valid_stars(stmt):
        return None, "wildcard_not_allowed"
    tables = list(stmt.find_all(exp.Table))
    if len(tables) != 1 or stmt.find(exp.Subquery, exp.CTE) or any(n.comments for n in stmt.walk()):
        return None, "table_mismatch"
    tbl = tables[0]
    if (
        not isinstance(tbl.this, exp.Identifier)
        or tbl.catalog
        or tbl.db.casefold() in BLOCKED_SYSTEM_SCHEMAS
        or tbl.name != dataset.source_table
        or tbl.db != (dataset.source_schema or "")
        or (tbl.args.get("alias") and tbl.args["alias"].columns)
    ):
        return None, "table_mismatch"
    allowed = authorized_names(dataset, restricted | sensitive_cols)
    # Use the execution gateway's dialect-aware binding checks too. In PostgreSQL
    # "CITY" is a different physical identifier from city.
    try:
        check_allowed_columns(stmt, sorted(allowed), dialect)
    except (QueryGuardError, sqlglot.errors.SqlglotError, ValueError):
        return None, "restricted_or_no_egress_field"
    for col in stmt.find_all(exp.Column):
        if (
            col.catalog
            or col.db
            or (col.table and col.table != tbl.alias_or_name)
            or col.name.casefold() not in allowed
            or col.name == tbl.alias_or_name
        ):
            return None, "restricted_or_no_egress_field"
    if stmt.find(exp.Placeholder, exp.Parameter) or not safe_text(
        sql_text, restricted | sensitive_cols
    ):
        return None, "restricted_or_no_egress_field"
    return sql_text, None


def _golden_relevance_score(
    g: GoldenSQL,
    *,
    question: str,
    hit_scores: dict[uuid.UUID, float],
    active_metric_codes: set[str],
) -> float:
    g_id = getattr(g, "id", None)
    if g_id is not None and g_id in hit_scores:
        return hit_scores[g_id]
    extras = [
        getattr(g, "code", None) or "",
        *(getattr(g, "variants_json", None) or []),
        *(getattr(g, "tags_json", None) or []),
        *(getattr(g, "metric_codes_json", None) or []),
    ]
    kw_score, _, _ = _keyword_score_detail(question, getattr(g, "question", "") or "", extras)
    # Small overlap credit if golden SQL references an actively matched metric
    g_metrics = {str(mc).casefold() for mc in (getattr(g, "metric_codes_json", None) or [])}
    if g_metrics and active_metric_codes and (g_metrics & active_metric_codes):
        kw_score = max(kw_score, 0.45)
    return kw_score


def build_planner_context(
    *,
    mode: Literal["track1", "track2"],
    question: str,
    dataset: Dataset,
    metrics: list[Metric],
    dimensions: list[Dimension],
    rules: list[BusinessRule],
    golden_sqls: list[GoldenSQL],
    restricted_columns: set[str] | None = None,
    metric_hits: list[SemanticSearchHit] | None = None,
    dim_hits: list[SemanticSearchHit] | None = None,
    rule_hits: list[SemanticSearchHit] | None = None,
    golden_hits: list[SemanticSearchHit] | None = None,
    resolution_dim_codes: set[str] | None = None,
    dialect: str = "postgres",
    inventory_complete: bool = True,
) -> PlannerContext:
    """Filter, rank, preserve dependencies, and validate context prior to prompt assembly."""
    target_dialect = normalize_dialect(dialect)
    restricted = {c.casefold() for c in (restricted_columns or set())}
    ds_id = getattr(dataset, "id", None)
    default_time_col = (getattr(dataset, "default_time_column", None) or "").strip().casefold()
    q_low = question.casefold()

    m_hit_scores: dict[uuid.UUID, float] = {}
    for h in metric_hits or []:
        if ds_id is None or h.dataset_id == ds_id:
            m_hit_scores[h.id] = max(m_hit_scores.get(h.id, 0.0), h.score)
    d_hit_scores: dict[uuid.UUID, float] = {}
    for h in dim_hits or []:
        if ds_id is None or h.dataset_id == ds_id:
            d_hit_scores[h.id] = max(d_hit_scores.get(h.id, 0.0), h.score)
    r_hit_scores: dict[uuid.UUID, float] = {}
    for h in rule_hits or []:
        r_hit_scores[h.id] = max(r_hit_scores.get(h.id, 0.0), h.score)
    g_hit_scores: dict[uuid.UUID, float] = {}
    for h in golden_hits or []:
        if ds_id is None or h.dataset_id == ds_id:
            g_hit_scores[h.id] = max(g_hit_scores.get(h.id, 0.0), h.score)

    res_dims = {c.casefold() for c in (resolution_dim_codes or set())}
    included_log: list[ContextDecisionItem] = []
    excluded_log: list[ContextDecisionItem] = []

    raw_columns = [
        {
            "name": str(col["name"]),
            "type": str(col.get("type") or col.get("data_type") or "unknown"),
            "role": str(col.get("role") or ""),
            "comment": str(col.get("comment") or col.get("description") or ""),
        }
        for col in (getattr(dataset, "columns_json", None) or [])
        if isinstance(col, dict) and col.get("name")
    ]
    allowed_col_names = authorized_names(dataset, restricted)
    restricted.update(field_names(dataset) - allowed_col_names)

    # Pre-index sensitive / no_egress / protected dimensions for rule & golden checks
    sensitive_dim_keys: set[str] = set()
    protected_filter_keys: set[str] = set()
    dims_by_code: dict[str, Dimension] = {}
    for d in dimensions:
        dims_by_code[d.code.casefold()] = d
        if d.name:
            dims_by_code[d.name.casefold()] = d
        if d.no_egress or d.is_sensitive or (restricted & _dim_identifiers(d)):
            sensitive_dim_keys.update(_dim_identifiers(d))
        if (
            getattr(d, "value_mode", "enum") == "open_entity"
            or d.no_egress
            or d.is_sensitive
            or len(getattr(d, "enum_values_json", None) or []) > 50
        ):
            protected_filter_keys.update(_dim_identifiers(d))

    restricted.update(sensitive_dim_keys & field_names(dataset))
    allowed_col_names -= sensitive_dim_keys
    for raw_col in raw_columns:
        raw_col["comment"] = safe_text(
            raw_col["comment"], restricted | sensitive_dim_keys, inventory_complete
        )

    # 1. Business rules (scope to dataset, always keep mandatory rules)
    selected_rules: list[BusinessRule] = []
    rule_dep_cols: set[str] = set()
    for r in rules:
        if not safe_text(
            f"{r.title} {r.rule_text}", restricted | sensitive_dim_keys, inventory_complete
        ):
            continue
        r_code = str(getattr(r, "code", None) or r.title)[:48]
        if not r.is_active:
            excluded_log.append(
                ContextDecisionItem("business_rule", r_code, r.title, False, "inactive")
            )
            continue
        if r.dataset_id is not None and ds_id is not None and r.dataset_id != ds_id:
            excluded_log.append(
                ContextDecisionItem("business_rule", r_code, r.title, False, "other_dataset_rule")
            )
            continue
        r_cols = _extract_sql_columns(r.sql_expr, target_dialect)
        # Never leak sensitive/restricted rule expressions into prompt text
        if r_cols & (restricted | sensitive_dim_keys):
            excluded_log.append(
                ContextDecisionItem(
                    "business_rule", r_code, r.title, False, "references_restricted_column"
                )
            )
            continue
        is_mandatory = r.rule_type == "default_filter" or r.priority <= 10
        r_id = getattr(r, "id", None)
        is_hit = r_id is not None and r_id in r_hit_scores
        triggered = any(
            t and t.casefold() in q_low for t in (getattr(r, "triggers_json", None) or [])
        )
        if is_mandatory:
            selected_rules.append(r)
            rule_dep_cols.update(r_cols)
            included_log.append(
                ContextDecisionItem("business_rule", r_code, r.title, True, "mandatory_rule")
            )
        elif is_hit or triggered:
            selected_rules.append(r)
            rule_dep_cols.update(r_cols)
            included_log.append(
                ContextDecisionItem(
                    "business_rule",
                    r_code,
                    r.title,
                    True,
                    "retrieval_or_trigger_match",
                    score=r_hit_scores.get(r_id) if r_id is not None else None,
                )
            )
        else:
            excluded_log.append(
                ContextDecisionItem(
                    "business_rule", r_code, r.title, False, "unmatched_optional_rule"
                )
            )

    # 2. Metrics (filter ineligible, rank relevant + certified, track column dependencies)
    metrics_by_code: dict[str, Metric] = {}
    metric_candidates: list[tuple[float, int, Metric, str]] = []
    metric_denied = restricted | sensitive_dim_keys
    for m in metrics:
        if not metric_key(m, allowed_col_names, denied=metric_denied, dialect=target_dialect):
            continue
        metrics_by_code[m.code.casefold()] = m
        if not m.is_active:
            excluded_log.append(ContextDecisionItem("metric", m.code, m.name, False, "inactive"))
            continue
        if m.no_egress:
            excluded_log.append(ContextDecisionItem("metric", m.code, m.name, False, "no_egress"))
            continue
        if m.compute_mode == "python" and m.status != "certified":
            excluded_log.append(
                ContextDecisionItem("metric", m.code, m.name, False, "uncertified_python_metric")
            )
            continue
        if mode == "track2" and m.compute_mode == "python":
            excluded_log.append(
                ContextDecisionItem("metric", m.code, m.name, False, "python_metric_track1_only")
            )
            continue
        explicit_named = (
            m.code.casefold() in q_low
            or (len(m.name) >= 2 and m.name.casefold() in q_low)
            or any(len(s) >= 2 and s.casefold() in q_low for s in (m.synonyms_json or []))
        )
        if m.status == "deprecated" and not explicit_named:
            excluded_log.append(ContextDecisionItem("metric", m.code, m.name, False, "deprecated"))
            continue
        m_id = getattr(m, "id", None)
        h_score = m_hit_scores.get(m_id, 0.0) if m_id is not None else 0.0
        if explicit_named:
            score = max(h_score, 0.85)
            reason = "explicit_or_synonym_match"
        elif h_score > 0:
            score = h_score
            reason = "retrieval_match"
        else:
            score = 0.0
            reason = "context_budget_kept"
        cert_rank = 1 if m.status == "certified" else 0
        metric_candidates.append((score, cert_rank, m, reason))

    metric_candidates.sort(key=lambda item: (-item[0], -item[1], item[2].code))
    selected_metrics: list[Metric] = []
    metric_dep_cols: set[str] = set()
    active_metric_codes: set[str] = set()
    has_relevant_metric = any(item[0] > 0 for item in metric_candidates)
    for idx, (score, _cert, m, reason) in enumerate(metric_candidates):
        keep = (
            score > 0
            or (not has_relevant_metric and idx < _MAX_METRICS_BUDGET)
            or (idx < _MAX_METRICS_BUDGET and len(metric_candidates) <= _MAX_METRICS_BUDGET)
        )
        if keep and len(selected_metrics) < _MAX_METRICS_BUDGET:
            selected_metrics.append(m)
            if score > 0:
                active_metric_codes.add(m.code.casefold())
            metric_dep_cols.update(_extract_sql_columns(m.expression_sql, target_dialect))
            metric_dep_cols.update(python_dependencies(m))
            included_log.append(
                ContextDecisionItem(
                    "metric", m.code, m.name, True, reason, score=score if score > 0 else None
                )
            )
        else:
            exc_reason = "over_budget" if score > 0 else "low_relevance"
            excluded_log.append(
                ContextDecisionItem(
                    "metric", m.code, m.name, False, exc_reason, score=score if score > 0 else None
                )
            )

    # 3. Validate Golden SQLs FIRST, check relevance, rank, THEN slice [:3]!
    valid_golden_pool: list[tuple[float, int, GoldenSQL, Any]] = []
    for g in golden_sqls:
        if not safe_text(g.question, restricted | sensitive_dim_keys, inventory_complete):
            continue
        g_code = str(getattr(g, "code", None) or getattr(g, "id", "golden"))[:32]
        g_label = str(getattr(g, "question", "") or "")[:48]
        if mode == "track1":
            validated_spec, skip_reason = _validate_track1_golden(
                g,
                dataset=dataset,
                metrics_by_code=metrics_by_code,
                dims_by_code=dims_by_code,
                allowed_col_names=allowed_col_names,
                restricted=restricted,
                sensitive_dim_keys=sensitive_dim_keys,
                protected_filter_keys=protected_filter_keys,
            )
            if skip_reason is not None or validated_spec is None:
                excluded_log.append(
                    ContextDecisionItem(
                        "golden_sql", g_code, g_label, False, skip_reason or "invalid"
                    )
                )
                continue
            rel = _golden_relevance_score(
                g,
                question=question,
                hit_scores=g_hit_scores,
                active_metric_codes=active_metric_codes,
            )
            if rel < _MIN_GOLDEN_RELEVANCE:
                excluded_log.append(
                    ContextDecisionItem(
                        "golden_sql", g_code, g_label, False, "low_relevance", score=rel
                    )
                )
                continue
            valid_golden_pool.append((rel, int(getattr(g, "hit_count", 0) or 0), g, validated_spec))
        else:
            validated_sql, skip_reason = _validate_track2_golden(
                g,
                dataset=dataset,
                dialect=target_dialect,
                restricted=restricted,
                sensitive_cols=sensitive_dim_keys,
            )
            if skip_reason is not None or validated_sql is None:
                excluded_log.append(
                    ContextDecisionItem(
                        "golden_sql", g_code, g_label, False, skip_reason or "invalid"
                    )
                )
                continue
            rel = _golden_relevance_score(
                g,
                question=question,
                hit_scores=g_hit_scores,
                active_metric_codes=active_metric_codes,
            )
            if rel < _MIN_GOLDEN_RELEVANCE:
                excluded_log.append(
                    ContextDecisionItem(
                        "golden_sql", g_code, g_label, False, "low_relevance", score=rel
                    )
                )
                continue
            valid_golden_pool.append((rel, int(getattr(g, "hit_count", 0) or 0), g, validated_sql))

    valid_golden_pool.sort(key=lambda item: (-item[0], -item[1]))
    golden_examples: list[dict[str, Any]] = []
    golden_dep_cols: set[str] = set()
    for idx, (rel, _hits, g, payload) in enumerate(valid_golden_pool):
        g_code = str(getattr(g, "code", None) or getattr(g, "id", "golden"))[:32]
        g_label = str(getattr(g, "question", "") or "")[:48]
        if idx < _MAX_GOLDEN_EXAMPLES:
            if mode == "track1":
                golden_examples.append({"question": g.question, "spec": payload})
                for f in payload.get("dimensions") or []:
                    golden_dep_cols.add(str(f).casefold())
                tr = payload.get("time_range")
                if isinstance(tr, dict) and tr.get("column"):
                    golden_dep_cols.add(str(tr["column"]).casefold())
            else:
                golden_examples.append({"question": g.question, "sql": payload})
                golden_dep_cols.update(_extract_sql_columns(payload, target_dialect))
            included_log.append(
                ContextDecisionItem(
                    "golden_sql", g_code, g_label, True, "validated_relevant", score=rel
                )
            )
        else:
            excluded_log.append(
                ContextDecisionItem(
                    "golden_sql", g_code, g_label, False, "truncated_top_k", score=rel
                )
            )

    # 4. Dimensions (preserve time, matched, resolution, rule/metric/golden deps; block sensitive)
    dim_candidates: list[tuple[int, float, int, Dimension, str]] = []
    needed_dim_cols = rule_dep_cols | metric_dep_cols | golden_dep_cols
    if default_time_col:
        needed_dim_cols.add(default_time_col)

    for orig_idx, d in enumerate(dimensions):
        d_ids = _dim_identifiers(d)
        if not d.is_active:
            excluded_log.append(ContextDecisionItem("dimension", d.code, d.name, False, "inactive"))
            continue
        if d.no_egress:
            excluded_log.append(
                ContextDecisionItem("dimension", d.code, d.name, False, "no_egress")
            )
            continue
        if d.is_sensitive:
            excluded_log.append(
                ContextDecisionItem("dimension", d.code, d.name, False, "sensitive")
            )
            continue
        if restricted & d_ids:
            excluded_log.append(
                ContextDecisionItem("dimension", d.code, d.name, False, "cls_restricted")
            )
            continue

        d_id = getattr(d, "id", None)
        h_score = d_hit_scores.get(d_id, 0.0) if d_id is not None else 0.0
        is_time = bool(d.is_time_dimension or getattr(d, "value_mode", "enum") == "time")
        is_res = d.code.casefold() in res_dims
        is_dep = bool(d_ids & needed_dim_cols)
        explicit_named = (
            d.code.casefold() in q_low
            or (len(d.name) >= 2 and d.name.casefold() in q_low)
            or any(
                len(s) >= 2 and "=" not in s and s.casefold() in q_low
                for s in (getattr(d, "synonyms_json", None) or [])
            )
        )
        if is_res:
            tier, score, reason = 4, max(h_score, 0.95), "entity_resolution"
        elif explicit_named:
            tier, score, reason = 3, max(h_score, 0.85), "explicit_or_synonym_match"
        elif h_score > 0:
            tier, score, reason = 3, h_score, "retrieval_match"
        elif is_time:
            tier, score, reason = 2, 0.5, "time_dimension_kept"
        elif is_dep:
            tier, score, reason = 2, 0.4, "dependency_kept"
        else:
            tier, score, reason = 1, 0.0, "context_budget_kept"
        dim_candidates.append((tier, score, orig_idx, d, reason))

    dim_candidates.sort(key=lambda item: (-item[0], -item[1], item[2]))
    selected_dims: list[Dimension] = []
    dim_dep_cols: set[str] = set()
    keep_all_small_dims = len(dim_candidates) <= _MAX_DIMENSIONS_BUDGET
    for tier, score, _orig_idx, d, reason in dim_candidates:
        must_keep = tier >= 2 or keep_all_small_dims
        if must_keep and (len(selected_dims) < _MAX_DIMENSIONS_BUDGET or tier >= 3):
            selected_dims.append(d)
            dim_dep_cols.update(_extract_sql_columns(d.column_expr, target_dialect))
            dim_dep_cols.add(d.code.casefold())
            included_log.append(
                ContextDecisionItem(
                    "dimension",
                    d.code,
                    d.name,
                    True,
                    reason,
                    score=score if score > 0 else None,
                )
            )
        else:
            exc_reason = "over_budget" if tier >= 2 else "low_relevance"
            excluded_log.append(ContextDecisionItem("dimension", d.code, d.name, False, exc_reason))

    # 5. Schema columns (always retain deps/time/matched, exclude CLS-restricted)
    col_budget = _MAX_COLUMNS_TRACK1_BUDGET if mode == "track1" else _MAX_COLUMNS_TRACK2_BUDGET
    required_cols = metric_dep_cols | dim_dep_cols | rule_dep_cols | golden_dep_cols
    if default_time_col:
        required_cols.add(default_time_col)

    col_candidates: list[tuple[int, dict[str, str], str]] = []
    for col in raw_columns:
        c_low = col["name"].casefold()
        if c_low in restricted:
            excluded_log.append(
                ContextDecisionItem("column", "[受限列]", "[受限列]", False, "cls_restricted")
            )
            continue
        if c_low == default_time_col:
            col_candidates.append((4, col, "default_time_column"))
        elif c_low in required_cols:
            col_candidates.append((3, col, "asset_dependency"))
        elif c_low in q_low or (
            col["comment"] and len(col["comment"]) >= 2 and col["comment"].casefold() in q_low
        ):
            col_candidates.append((3, col, "question_match"))
        elif mode == "track2" and not selected_metrics and not selected_dims:
            # Cold-start unmodeled table: retain schema columns up to budget
            col_candidates.append((2, col, "unmodeled_schema"))
        elif len(raw_columns) <= col_budget:
            col_candidates.append((1, col, "schema_budget_kept"))
        else:
            col_candidates.append((0, col, "unmatched_over_budget"))

    col_candidates.sort(key=lambda item: (-item[0], item[1]["name"]))
    selected_cols: list[dict[str, str]] = []
    for tier, col, reason in col_candidates:
        if tier >= 1 and (len(selected_cols) < col_budget or tier >= 3):
            selected_cols.append(col)
            included_log.append(
                ContextDecisionItem("column", col["name"], col["name"], True, reason)
            )
        else:
            exc_reason = "over_budget" if tier >= 1 else reason
            excluded_log.append(
                ContextDecisionItem("column", col["name"], col["name"], False, exc_reason)
            )

    def _counts(asset_type: str, before: int) -> dict[str, int]:
        inc = sum(1 for i in included_log if i.asset_type == asset_type)
        exc = sum(1 for i in excluded_log if i.asset_type == asset_type)
        return {"before": before, "included": inc, "excluded": exc}

    summary_counts = {
        "metric": _counts("metric", len(metrics)),
        "dimension": _counts("dimension", len(dimensions)),
        "column": _counts("column", len(raw_columns)),
        "business_rule": _counts("business_rule", len(rules)),
        "golden_sql": _counts("golden_sql", len(golden_sqls)),
    }

    return PlannerContext(
        mode=mode,
        metrics=selected_metrics,
        dimensions=selected_dims,
        columns=selected_cols,
        rules=selected_rules,
        golden_examples=golden_examples,
        included=included_log,
        excluded=excluded_log,
        summary_counts=summary_counts,
        inventory_complete=inventory_complete,
    )
