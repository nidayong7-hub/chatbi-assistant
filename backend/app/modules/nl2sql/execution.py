"""Shared guarded execution of deterministic multi-input Track 1 plans."""

from __future__ import annotations

import time
from datetime import date
from typing import Any

from app.core.errors import AppError, BadRequestError, ServiceUnavailableError
from app.db.models.audit import QueryTraceStep
from app.modules.datasources.connectors.base import DataSourceConnector, QueryResult
from app.modules.nl2sql.compiler import CompiledSpecResult, InputQuery, shift_period
from app.modules.nl2sql.contracts import SemanticQuerySpec
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle
from app.modules.python_metrics.sandbox import run_python
from app.modules.query_guard import GuardedQueryResult, SqlGlotQueryGuardrail, UserSecurityContext


def guard_inputs(
    plan: CompiledSpecResult,
    bundle: ResolvedDatasetBundle,
    ctx: UserSecurityContext,
    guardrail: SqlGlotQueryGuardrail,
) -> list[GuardedQueryResult]:
    """Validate every input before any execution. Internal probes have their own bound."""
    guarded = []
    for item in plan.inputs:
        cfg = bundle.build_guard_config()
        cfg.max_rows = item.max_rows + 1
        result = guardrail.validate_and_rewrite(
            item.sql, user_ctx=ctx, dataset_cfg=cfg, source_dialect=bundle.dialect
        )
        if result.enforced_limit != item.max_rows + 1:
            raise BadRequestError("输入探测行数不完整", code="INPUT_PROBE_LIMIT")
        guarded.append(result)
    return guarded


async def fetch_input(
    connector: DataSourceConnector, query: GuardedQueryResult, timeout_seconds: int
) -> QueryResult:
    try:
        return await connector.execute_sync(
            query.guarded_sql,
            timeout_seconds=min(timeout_seconds, 30),
            max_rows=query.enforced_limit,
        )
    except Exception as exc:
        raise ServiceUnavailableError("只读输入查询失败", code="INPUT_QUERY_FAILED") from exc


async def compute_input(
    item: InputQuery, groups: list[str], data: QueryResult, spans: list[QueryTraceStep], offset: int
) -> list[list[Any]]:
    start = time.perf_counter()
    error = None
    count = max(data.row_count, len(data.rows))
    try:
        if data.truncated or count > item.max_rows:
            raise BadRequestError(
                "计算输入超限，请缩小筛选范围",
                code="PYTHON_ROW_LIMIT" if item.python else "GROUP_ROW_LIMIT",
            )
        if data.row_count != len(data.rows):
            raise BadRequestError("输入行数不完整", code="INPUT_INCOMPLETE")
        if [c.lower() for c in data.columns] != [c.lower() for c in item.columns]:
            raise BadRequestError("输入列与指标定义不一致", code="INPUT_COLUMNS")
        if not item.python:
            return data.rows
        return await run_python(item.python, groups, item.columns, data.rows)
    except AppError as exc:
        error = exc.code
        raise
    except Exception as exc:
        error = "PYTHON_COMPUTE_FAILED"
        raise BadRequestError("计算失败，请检查输入与返回类型", code=error) from exc
    finally:
        if item.python:
            spans.append(
                QueryTraceStep(
                    span_kind="PYTHON_COMPUTE",
                    stage="execute",
                    name="Python 指标隔离计算",
                    start_offset_ms=offset,
                    duration_ms=max(1, int((time.perf_counter() - start) * 1000)),
                    status="error" if error else "ok",
                    error_code=error,
                    error_message=error,
                    summary=error or "本地计算完成",
                    attributes_json={
                        "scope": item.python.scope,
                        "input_rows": count,
                        "period": item.period,
                    },
                )
            )


Group = tuple[Any, ...]
Values = dict[str, Any]


def _period_key(key: Group, index: int | None, period: str) -> Group:
    if index is None:
        return key
    parts = list(key)
    month = date.fromisoformat(str(key[index])[:10])
    parts[index] = shift_period(month, -12 if period == "yoy" else -1).isoformat()
    return tuple(parts)


def _project(
    plan: CompiledSpecResult,
    spec: SemanticQuerySpec,
    periods: dict[str, dict[Group, Values]],
    limit: int,
) -> QueryResult:
    metrics = plan.resolved_metrics
    dims = plan.resolved_dimensions
    columns = [*dims, *metrics]
    for suffix in [*spec.comparisons, *(["share"] if spec.share else [])]:
        columns.extend(f"{code}_{suffix}" for code in metrics)
    current = periods["current"]
    totals = (
        {m: sum(float(values.get(m) or 0) for values in current.values()) for m in metrics}
        if spec.share
        else {}
    )
    rows = []
    for key, values in current.items():
        row = [*key, *(values.get(m) for m in metrics)]
        for period in spec.comparisons:
            previous = periods[period].get(_period_key(key, plan.time_index, period), {})
            for code in metrics:
                a, b = values.get(code), previous.get(code)
                row.append(
                    None
                    if a is None or b is None or float(b) == 0
                    else (float(a) - float(b)) / float(b)
                )
        if spec.share:
            row.extend(
                float(values[m]) / totals[m] if values.get(m) is not None and totals[m] else None
                for m in metrics
            )
        rows.append(row)
    for field, desc in reversed(plan.order):
        idx = columns.index(field)
        rows.sort(
            key=lambda r: (
                r[idx] is not None if desc else r[idx] is None,
                float(r[idx]) if idx >= len(dims) and r[idx] is not None else r[idx],
            ),
            reverse=desc,
        )
    visible = rows[:limit]
    return QueryResult(
        columns=columns,
        column_types=["text"] * len(dims) + ["numeric"] * (len(columns) - len(dims)),
        rows=visible,
        row_count=len(visible),
        duration_ms=0,
        truncated=len(rows) > limit and (spec.top_n is None or limit < spec.top_n),
    )


async def execute_inputs(
    plan: CompiledSpecResult,
    spec: SemanticQuerySpec,
    bundle: ResolvedDatasetBundle,
    connector: DataSourceConnector,
    queries: list[GuardedQueryResult],
    spans: list[QueryTraceStep],
    offset: int,
) -> QueryResult:
    start = time.perf_counter()
    periods: dict[str, dict[Group, Values]] = {}
    n = len(plan.resolved_dimensions)
    for item, query in zip(plan.inputs, queries, strict=True):
        data = await fetch_input(connector, query, bundle.datasource.default_timeout_seconds)
        rows = await compute_input(
            item,
            plan.resolved_dimensions,
            data,
            spans,
            offset + int((time.perf_counter() - start) * 1000),
        )
        target = periods.setdefault(item.period, {})
        for row in rows:
            group = row[:n]
            if plan.time_index is not None:
                group[plan.time_index] = str(group[plan.time_index])[:10]
            values = target.setdefault(tuple(group), {})
            values.update(zip(item.metrics, row[n:], strict=True))
    limit = bundle.build_guard_config(max_rows=spec.top_n or spec.limit).max_rows
    result = _project(plan, spec, periods, limit)
    result.duration_ms = int((time.perf_counter() - start) * 1000)
    return result
