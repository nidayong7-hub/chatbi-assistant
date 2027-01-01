"""DLP-safe prompt builders for LLMGateway (schema-only; zero raw rows or DB stack traces)."""

from __future__ import annotations

import json
import re
from typing import Any

from app.db.models.semantic import BusinessRule, Dataset, Dimension, GoldenSQL, Metric
from app.modules.access.engine import extract_column_names
from app.modules.catalog_policy import authorized_names, field_names, metric_key, safe_text
from app.modules.nl2sql.context_builder import PlannerContext, build_planner_context
from app.modules.semantic.schemas import SemanticSearchHit


def _effective_column_policy(
    dataset: Dataset,
    dimensions: list[Dimension],
    restricted_columns: set[str] | None,
) -> tuple[set[str], set[str]]:
    restricted = {c.casefold() for c in (restricted_columns or set()) if c}
    ds_fields = field_names(dataset)
    allowed = authorized_names(dataset, restricted)
    sensitive_ids: set[str] = set()
    for d in dimensions:
        if not d.is_active:
            continue
        if d.no_egress or d.is_sensitive:
            extracted = extract_column_names(d.column_expr)
            if extracted is None:
                allowed.clear()
                sensitive_ids.update(ds_fields)
            else:
                allowed -= extracted
                sensitive_ids.update(extracted)
            sensitive_ids.add(d.code.casefold())
    denied = restricted | sensitive_ids | (ds_fields - allowed)
    return allowed, denied


def _dimension_context(
    dimensions: list[Dimension],
    restricted: set[str],
    *,
    inventory_complete: bool = True,
) -> list[dict[str, Any]]:
    result = []
    for d in dimensions:
        identifiers = set(re.findall(r"\w+", (d.column_expr or "").casefold())) | {
            d.code.casefold()
        }
        if not d.is_active or d.no_egress or d.is_sensitive or restricted & identifiers:
            continue
        safe_name = safe_text(d.name, restricted, inventory_complete)
        if not safe_name:
            continue
        entry: dict[str, Any] = {
            "code": d.code,
            "name": safe_name,
            "type": d.data_type,
            "is_time": d.is_time_dimension,
            "synonyms": [
                cleaned
                for s in (d.synonyms_json or [])
                if isinstance(s, str)
                and "=" not in s
                and (cleaned := safe_text(s, restricted, inventory_complete))
            ],
        }
        if d.value_mode == "time" or d.is_time_dimension:
            entry["default_granularity"] = d.default_time_granularity
            entry["allowed_granularities"] = d.allowed_granularities_json or []
        raw = d.enum_values_json or [] if d.value_mode == "enum" and not d.is_time_dimension else []
        if 0 < len(raw) <= 50:
            values = list(
                dict.fromkeys(
                    cleaned
                    for v in raw
                    if isinstance(v, str)
                    and v.strip()
                    and len(v) <= 128
                    and v.isprintable()
                    and (cleaned := safe_text(v.strip(), restricted, inventory_complete))
                )
            )
            if values:
                entry["enum_values"] = values
        result.append(entry)
    return result


def _schema_columns_summary(dataset: Dataset, allowed: set[str]) -> list[dict[str, str]]:
    """Return strictly schema-only metadata (compatible with DLP content_kind='schema')."""
    out: list[dict[str, str]] = []
    for col in dataset.columns_json or []:
        if not isinstance(col, dict) or str(col.get("name") or "").casefold() not in allowed:
            continue
        out.append(
            {
                "name": str(col["name"]),
                "type": str(col.get("type") or col.get("data_type") or "unknown"),
                "role": str(col.get("role") or ""),
            }
        )
    return out


def build_rewrite_messages(
    *,
    question: str,
    history: list[dict[str, str]],
    domain_name: str,
) -> list[dict[str, Any]]:
    """Prompt to resolve pronouns and follow-up references into a standalone BI question."""
    system = (
        "你是企业 BI 问数助手的指代改写模块。"
        "结合最近对话上下文，将当前提问改写为独立、无歧义的中文数据查询问题。"
        '只输出严格 JSON：{"rewritten_question": "...", "needs_rewrite": true/false}。'
        "禁止输出 SQL 或编造数据。"
    )
    role_labels = {"user": "用户", "assistant": "助手", "system": "系统"}
    history_lines = [
        f"- {role_labels.get(str(m.get('role', 'user')).lower(), '用户')}: "
        f"{str(m.get('content', ''))[:200]}"
        for m in history[-4:]
    ]
    user_payload = (
        f"主题域：{domain_name}\n"
        f"最近对话：\n" + "\n".join(history_lines) + "\n"
        f"当前提问：{question}"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user_payload},
    ]


def build_track1_spec_messages(
    *,
    question: str,
    dataset: Dataset,
    metrics: list[Metric],
    dimensions: list[Dimension],
    rules: list[BusinessRule],
    golden_sqls: list[GoldenSQL],
    restricted_columns: set[str] | None = None,
    planner_context: PlannerContext | None = None,
    metric_hits: list[SemanticSearchHit] | None = None,
    dim_hits: list[SemanticSearchHit] | None = None,
    rule_hits: list[SemanticSearchHit] | None = None,
    golden_hits: list[SemanticSearchHit] | None = None,
    resolution_dim_codes: set[str] | None = None,
    dialect: str = "postgres",
    inventory_complete: bool = True,
) -> list[dict[str, Any]]:
    """Prompt emitting strict Track 1 SemanticQuerySpec JSON."""
    pctx = planner_context or build_planner_context(
        mode="track1",
        question=question,
        dataset=dataset,
        metrics=metrics,
        dimensions=dimensions,
        rules=rules,
        golden_sqls=golden_sqls,
        restricted_columns=restricted_columns,
        metric_hits=metric_hits,
        dim_hits=dim_hits,
        rule_hits=rule_hits,
        golden_hits=golden_hits,
        resolution_dim_codes=resolution_dim_codes,
        dialect=dialect,
        inventory_complete=inventory_complete,
    )
    system = (
        "你是企业级 ChatBI 语义规划器（Track 1）。"
        "只能使用提供的 dataset、metric code、dimension code 生成严格符合 "
        "SemanticQuerySpec 的 JSON 对象，禁止输出自由 SQL 或额外字段。\n"
        "JSON 字段：dataset (string), metrics (string[]), dimensions (string[]), "
        "filters ([{field, op, value}]), "
        "time_range ({column, start?, end?, relative?, granularity?} | null), "
        "order_by ([{field, direction}]), limit (1..10000), "
        "top_n (1..10000 整数 | null，不需要排名时必须传 null 或省略，禁止传 0), "
        "comparisons (同比 ['yoy']、环比 ['mom'] 或两者，必须指定完整 time_range)，"
        "share (占比布尔值，分母为筛选后排名前全部分组之和)。"
        "时间序列同环比按日或月分组。排序可引用指标编码加 _yoy/_mom/_share。"
        "Python 指标仅引用编码。"
        "自由 CTE、复杂子查询、自定义窗口和明细应请求 Track 2。\n"
        '若规范无法准确表达问题，仅输出 {"needs_track2":true,"fallback_reason":"简述能力限制"}。'
        "不得省略条件。优先使用 enum_values 中的存储值，__LOCAL_ 前缀占位值须原样保留。"
        "枚举约束："
        "filters[].op 仅允许 eq/neq/gt/gte/lt/lte/in/not_in/between/like/"
        "is_null/is_not_null（禁止使用 =、!=、<>、>、< 等 SQL 符号；"
        "is_null/is_not_null 禁止传 value；in/not_in 传非空数组；between 传2元素数组）；"
        "time_range.relative 仅允许 today/yesterday/last_week/this_month/last_month/"
        "this_quarter/last_quarter/this_year/last_7_days/last_30_days/last_3_months；"
        "time_range.granularity 仅允许 hour/day/week/month/quarter/year；"
        "order_by[].direction 仅允许 asc/desc。"
    )
    inv_complete = inventory_complete and pctx.inventory_complete
    allowed, denied = _effective_column_policy(
        dataset, [*dimensions, *pctx.dimensions], restricted_columns
    )
    raw_time_col = (dataset.default_time_column or "").strip()
    safe_time_col = (
        raw_time_col
        if raw_time_col
        and raw_time_col.casefold() in allowed
        and safe_text(raw_time_col, denied, True)
        else None
    )
    safe_ds_name = safe_text(dataset.name, denied, inv_complete) or dataset.code
    safe_metrics: list[dict[str, Any]] = []
    for m in pctx.metrics:
        if not (
            m.is_active
            and not m.no_egress
            and (m.compute_mode != "python" or m.status == "certified")
        ):
            continue
        if not metric_key(m, allowed, denied=denied, dialect=dialect):
            continue
        safe_m_name = safe_text(m.name, denied, inv_complete)
        if not safe_m_name:
            continue
        safe_metrics.append(
            {
                "code": m.code,
                "name": safe_m_name,
                "unit": m.unit or "",
                "status": m.status,
                "synonyms": [
                    cleaned
                    for raw in (m.synonyms_json or [])
                    if isinstance(raw, str) and (cleaned := safe_text(raw, denied, inv_complete))
                ],
            }
        )
    safe_t1_rules: list[dict[str, str]] = []
    for r in pctx.rules:
        if not r.is_active:
            continue
        safe_t = safe_text(r.title, denied, inv_complete)
        if not safe_t:
            continue
        safe_r = safe_text(r.rule_text, denied, inv_complete) if r.rule_text else ""
        if r.rule_text and not safe_r:
            continue
        safe_t1_rules.append({"title": safe_t, "rule_text": safe_r, "type": r.rule_type})
    ctx = {
        "question": question,
        "dataset": {
            "code": dataset.code,
            "name": safe_ds_name,
            "default_time_column": safe_time_col,
            "columns": pctx.columns,
        },
        "metrics": safe_metrics,
        "dimensions": _dimension_context(pctx.dimensions, denied, inventory_complete=inv_complete),
        "business_rules": safe_t1_rules,
        "golden_examples": list(pctx.golden_examples),
    }
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(ctx, ensure_ascii=False)},
    ]


def build_track2_sql_messages(
    *,
    question: str,
    table_comment: str = "",
    dataset: Dataset,
    dialect: str,
    dimensions: list[Dimension] | None = None,
    metrics: list[Metric],
    rules: list[BusinessRule],
    golden_sqls: list[GoldenSQL],
    restricted_columns: set[str] | None = None,
    planner_context: PlannerContext | None = None,
    metric_hits: list[SemanticSearchHit] | None = None,
    dim_hits: list[SemanticSearchHit] | None = None,
    rule_hits: list[SemanticSearchHit] | None = None,
    golden_hits: list[SemanticSearchHit] | None = None,
    inventory_complete: bool = True,
) -> list[dict[str, Any]]:
    """Prompt emitting controlled single read-only SELECT SQL (Track 2)."""
    pctx = planner_context or build_planner_context(
        mode="track2",
        question=question,
        dataset=dataset,
        metrics=metrics,
        dimensions=dimensions or [],
        rules=rules,
        golden_sqls=golden_sqls,
        restricted_columns=restricted_columns,
        metric_hits=metric_hits,
        dim_hits=dim_hits,
        rule_hits=rule_hits,
        golden_hits=golden_hits,
        dialect=dialect,
        inventory_complete=inventory_complete,
    )
    table_ref = (
        f"{dataset.source_schema}.{dataset.source_table}"
        if dataset.source_schema
        else dataset.source_table
    )
    system = (
        f"你是企业级受控 SQL 生成器（Track 2），目标方言：{dialect}。"
        "优先采用 enum_values 中的存储值，禁止 JOIN。"
        f"只能查询表 {table_ref}，必须生成单条只读 SELECT 语句，禁止 DDL/DML/多语句/SELECT *。"
        '只输出严格 JSON：{"sql": "SELECT ...", "explanation": "简短说明"}。'
    )
    inv_complete = inventory_complete and pctx.inventory_complete
    allowed, denied = _effective_column_policy(
        dataset, [*(dimensions or []), *pctx.dimensions], restricted_columns
    )
    metrics_ref: list[dict[str, str]] = []
    for m in pctx.metrics:
        if not (m.is_active and not m.no_egress and m.compute_mode != "python"):
            continue
        canonical_expr = metric_key(m, allowed, denied=denied, dialect=dialect)
        if not canonical_expr:
            continue
        safe_m_name = safe_text(m.name, denied, inv_complete)
        if not safe_m_name:
            continue
        metrics_ref.append({"code": m.code, "name": safe_m_name, "expression": canonical_expr})
    safe_t2_rules: list[dict[str, str]] = []
    for r in pctx.rules:
        if not r.is_active:
            continue
        safe_t = safe_text(r.title, denied, inv_complete)
        if not safe_t:
            continue
        safe_r = safe_text(r.rule_text, denied, inv_complete) if r.rule_text else ""
        if r.rule_text and not safe_r:
            continue
        safe_t2_rules.append({"title": safe_t, "rule_text": safe_r})
    ctx = {
        "question": question,
        "table": table_ref,
        "table_comment": safe_text(table_comment, denied, inv_complete),
        "dialect": dialect,
        "columns": pctx.columns,
        "dimensions": _dimension_context(pctx.dimensions, denied, inventory_complete=inv_complete),
        "metrics_ref": metrics_ref,
        "business_rules": safe_t2_rules,
        "golden_sql_examples": list(pctx.golden_examples),
    }
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(ctx, ensure_ascii=False)},
    ]


def build_repair_messages(
    *,
    question: str,
    dataset: Dataset,
    dialect: str,
    failed_sql: str,
    safe_error_code: str,
    safe_error_hint: str,
    restricted_columns: set[str] | None = None,
    inventory_complete: bool = True,
) -> list[dict[str, Any]]:
    """Prompt for controlled SQL self-repair using strictly sanitized error codes/hints."""
    table_ref = (
        f"{dataset.source_schema}.{dataset.source_table}"
        if dataset.source_schema
        else dataset.source_table
    )
    system = (
        f"你是受控 SQL 修复器，目标方言：{dialect}。"
        f"仅允许查询表 {table_ref} 的单条只读 SELECT 语句，明确列出所需列名，禁止 SELECT *。"
        '只输出严格 JSON：{"sql": "SELECT ...", "explanation": "修复说明"}。'
    )
    allowed, denied = _effective_column_policy(dataset, [], restricted_columns)
    ctx = {
        "question": question,
        "table": table_ref,
        "dialect": dialect,
        "columns": _schema_columns_summary(dataset, allowed),
        "failed_sql": safe_text(failed_sql, denied, inventory_complete),
        "error_code": safe_error_code,
        "error_hint": safe_error_hint,
    }
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(ctx, ensure_ascii=False)},
    ]


def build_table_selection_messages(
    *,
    question: str,
    candidates: list[dict[str, Any]],
    signals: dict[str, Any],
) -> list[dict[str, Any]]:
    """Schema-only prompt for bounded LLM-assisted single-table selection."""
    candidate_codes = [str(c["code"]) for c in candidates if c.get("code")]
    system = (
        "你是企业级 ChatBI 的受限单表选表器。"
        "你只能从提供的 candidate_codes 中最多选择 1 个数据集，禁止编造表名、字段或 SQL。\n"
        f"合法 candidate_codes: {json.dumps(candidate_codes, ensure_ascii=False)}\n"
        "判断准则：\n"
        "1. 结合提问结构（指标、维度、筛选、时间粒度）与候选表字段/指标/时间粒度匹配"
        "最贴切的单表。\n"
        "2. 若多个候选仍难以区分、缺少关键区分依据、或可能存在业务口径歧义，"
        '必须返回 decision="clarify"。\n'
        "只输出严格 JSON："
        '{"decision": "select" | "clarify", "selected_dataset_code": string | null, '
        '"confidence": 0.0..1.0, "reason": "简短中文理由"}。'
    )
    ctx = {
        "question": question,
        "signals": signals,
        "candidates": candidates,
    }
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(ctx, ensure_ascii=False)},
    ]
