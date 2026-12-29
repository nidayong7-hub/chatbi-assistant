"""Deterministic dashboard plans. No free-form query or data from the browser."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import sqlglot
from sqlglot import exp

from app.core.errors import (
    AppError,
    ConflictError,
    ForbiddenError,
    ServiceUnavailableError,
    ValidationDomainError,
)
from app.db.base import utc_now
from app.db.models import Dimension, Metric
from app.modules.datasources.resolver import ConnectorResolver
from app.modules.nl2sql.compiler import compile_semantic_spec, shift_period
from app.modules.nl2sql.contracts import (
    OrderBySpec,
    SemanticFilter,
    SemanticQuerySpec,
    TimeRangeSpec,
)
from app.modules.nl2sql.execution import execute_inputs, fetch_input, guard_inputs
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle as Bundle
from app.modules.query_guard import SqlGlotQueryGuardrail

from .cache import datasource_limit_for, digest, options, snapshot, user_limit_for
from .layout import Board, Json, invalid, pending, safe_column
from .schemas import Card, Filters, Run


def count_metric(expr: str = "COUNT(*)") -> Metric:
    return Metric(
        code="dashboard_value",
        name="记录数",
        expression_sql=expr,
        compute_mode="sql",
        is_active=True,
        status="certified",
    )


def number(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool) or not math.isfinite(float(value)):
        raise invalid()
    if isinstance(value, Decimal | str) or (isinstance(value, int) and abs(value) > 2**53 - 1):
        return str(value)
    return value


def validate_aggregate(m: Metric, b: Bundle) -> None:
    if pending(m):
        raise ValidationDomainError("Python 草稿口径 · 认证后可计算", code="METRIC_NOT_EXECUTABLE")
    if m.compute_mode == "python":
        return
    expr = sqlglot.parse_one(m.expression_sql, read=b.dialect)
    aggregates = (exp.Sum, exp.Count, exp.Avg, exp.Min, exp.Max)
    if (
        not expr.find(*aggregates)
        or expr.find(exp.Window, exp.Subquery, exp.Select)
        or any(not col.find_ancestor(*aggregates) for col in expr.find_all(exp.Column))
    ):
        raise invalid()


def key_for(board: Board, c: Card, run: Run) -> str:
    tid = board.ctx.effective_tenant_id
    return ":".join(
        [
            f"tenant:{tid}",
            "dbd:v2",
            board.security,
            digest(board.token, board.key(c), tenant_id=tid),
            digest(run.filters.model_dump(mode="json"), "Asia/Shanghai", tenant_id=tid),
        ]
    )


async def read(board: Board, c: Card, run: Run, ref: str) -> Json:
    board.check(c)
    result = await snapshot(key_for(board, c, run), tenant_id=board.ctx.effective_tenant_id)
    if not result or result["result_ref"] != ref:
        raise ConflictError("结果已过期，请刷新", code="RESULT_EXPIRED")
    return dict(result)


def filters_for(
    board: Board, b: Bundle, f: Filters
) -> tuple[list[SemanticFilter], list[str], list[Json]]:
    tid = board.ctx.effective_tenant_id
    filters = []
    labels = []
    skipped = []
    seen = set()
    for sel in f.enums:
        if sel.key not in board.groups or sel.key in seen:
            raise invalid()
        seen.add(sel.key)
        dim = board.enums[sel.key]
        values = [
            options.get(digest(board.token, dim.id, ref, tenant_id=tid), tenant_id=tid)
            for ref in sel.refs
        ]
        if any(v not in dim.enum_values_json for v in values):
            raise ConflictError("筛选已过期，请重新选择", code="RESULT_EXPIRED")
        target = board.groups[sel.key].get(b.dataset.id)
        if not target:
            skipped.append(dict(key=str(dim.id), reason=dim.name + "未应用"))
            continue
        labels.append(target.name + " " + "、".join(values))
        filters.append(SemanticFilter(field=target.column_expr, op="in", value=values))
    return filters, labels, skipped


class Runner:
    def __init__(self, board: Board, b: Bundle, resolver: ConnectorResolver):
        self.board, self.b, self.resolver = board, b, resolver
        self.sql: list[str] = []
        self.today = datetime.now(ZoneInfo("Asia/Shanghai")).date()

    async def query(
        self,
        m: Metric,
        filters: list[SemanticFilter],
        *,
        window: TimeRangeSpec | None = None,
        group: str | None = None,
        top: int | None = None,
        history: bool = False,
    ) -> list[list[Any]]:
        tid = self.board.ctx.effective_tenant_id
        try:
            async with (
                user_limit_for(tid, self.board.ctx.user_id),
                datasource_limit_for(tid, self.b.datasource.id),
            ):
                return await self._execute(m, filters, window, group, top, history)
        except ForbiddenError as e:
            raise ForbiddenError("当前策略不允许此查询", code="SQL_GUARD_BLOCKED") from e
        except AppError as e:
            raise ValidationDomainError(
                "口径不可计算或超过安全上限", code="METRIC_NOT_EXECUTABLE"
            ) from e
        except Exception as e:
            raise ServiceUnavailableError("查询暂不可用", code="SOURCE_UNAVAILABLE") from e

    async def _execute(
        self,
        m: Metric,
        filters: list[SemanticFilter],
        window: TimeRangeSpec | None,
        group: str | None,
        top: int | None,
        history: bool,
    ) -> list[list[Any]]:
        b = self.b
        validate_aggregate(m, b)
        cfg = b.build_guard_config()
        if not cfg.allowed_columns or b.dataset.base_sql:
            raise invalid()
        if top and top > cfg.max_rows:
            raise invalid()
        spec = SemanticQuerySpec(
            dataset=b.dataset.code,
            metrics=[m.code],
            dimensions=[group] if group else [],
            filters=filters,
            time_range=window,
            limit=cfg.max_rows if group else 1,
            top_n=top,
            order_by=[OrderBySpec(field=group, direction="asc")] if group and not top else [],
        )
        plan = compile_semantic_spec(
            spec,
            dataset=b.dataset,
            metrics=[m],
            dimensions=[],
            business_rules=b.business_rules,
            dialect=b.dialect,
            today=self.today,
            apply_default_rules=True,
        )
        expected = [r.code or r.title for r in b.business_rules if r.rule_type == "default_filter"]
        if plan.applied_rule_codes != expected or plan.resolved_metrics != [m.code]:
            raise invalid()
        for sql in [i.sql for i in plan.inputs] or [plan.sql]:
            ast = sqlglot.parse_one(sql, read=b.dialect)
            for col in ast.find_all(exp.Column):
                if col.find_ancestor(exp.Order) and col.name == m.code:
                    continue
                if not isinstance(col.this, exp.Identifier) or not safe_column(b, col.this):
                    raise ForbiddenError("列不可用")
        guard = SqlGlotQueryGuardrail()
        ctx = self.board.ctx
        connector = self.resolver(b.datasource)
        if plan.inputs:
            if cfg.max_rows < 2:
                raise invalid()
            for item in plan.inputs:
                item.max_rows = min(item.max_rows, cfg.max_rows - 1)
            queries = guard_inputs(plan, b, ctx, guard)
            result = await execute_inputs(plan, spec, b, connector, queries, [], 0)
        else:
            q = guard.validate_and_rewrite(
                plan.sql, user_ctx=ctx, dataset_cfg=cfg, source_dialect=b.dialect
            )
            queries = [q]
            result = await fetch_input(connector, q, b.datasource.default_timeout_seconds)
        if (
            result.truncated
            or result.row_count != len(result.rows)
            or (group and not top and result.row_count >= cfg.max_rows)
        ):
            raise invalid()
        if self.board.dev:
            for query in queries:
                parsed = sqlglot.parse_one(query.guarded_sql, read=b.dialect)
                self.sql.append(
                    parsed.transform(
                        lambda n: exp.Placeholder() if isinstance(n, exp.Literal) else n
                    ).sql()
                )
        if any(len(row) != (2 if group else 1) for row in result.rows):
            raise invalid()
        if history:
            return result.rows
        return [[*row[:-1], number(row[-1])] for row in result.rows]

    async def history(self, f: Filters) -> tuple[str, str] | None:
        col = self.b.dataset.default_time_column
        if not col or not safe_column(self.b, col):
            return None
        filters, _, _ = filters_for(self.board, self.b, f)
        bounds = []
        for agg in (exp.Min, exp.Max):
            rows = await self.query(
                count_metric(agg(this=exp.column(col)).sql()), filters, history=True
            )
            if not rows or not rows[0][0]:
                return None
            bounds.append(date.fromisoformat(str(rows[0][0])[:10]).isoformat())
        return bounds[0], bounds[1]

    async def card(self, c: Card, f: Filters) -> Json:
        board, b = self.board, self.b
        board.check(c)
        m = board.metrics[c.metric_id] if c.metric_id else count_metric()
        if pending(m):
            raise ValidationDomainError(
                "Python 草稿口径 · 认证后可计算", code="METRIC_NOT_EXECUTABLE"
            )
        filters, labels, skipped = filters_for(board, b, f)
        col = b.dataset.default_time_column
        chart = c.chart_type
        if col and not safe_column(b, col):
            raise ForbiddenError("时间列不可用", code="SQL_GUARD_BLOCKED")
        if not col:
            skipped.append(dict(key="date", reason="日期未应用"))

        def period(n: int) -> TimeRangeSpec | None:
            if not col:
                return None
            return TimeRangeSpec(
                column=col,
                start=shift_period(f.start, n),
                end=shift_period(f.end, n),
                granularity=f.grain if chart == "line" else None,
            )

        dim: Dimension | None = (
            board.enums[c.options.dimension_ids[0]] if c.options.dimension_ids else None
        )
        if chart == "line" and any(
            t.dataset_id == c.dataset_id
            and t.allowed_granularities_json
            and f.grain not in t.allowed_granularities_json
            for t in board.times.values()
        ):
            raise invalid()
        group = dim.column_expr if dim else col if chart == "line" else None
        rows = await self.query(
            m, filters, window=period(0), group=group, top=c.options.top_n if dim else None
        )
        warnings = []
        shares = False
        if dim:
            if any(
                str(row[0]) not in dim.enum_values_json
                or board.public_text(str(row[0])) != str(row[0])
                for row in rows
            ):
                raise invalid()
            if chart in ("pie", "table"):
                expr = (
                    sqlglot.parse_one(m.expression_sql, read=b.dialect)
                    if m.compute_mode == "sql"
                    else None
                )
                additive = isinstance(expr, exp.Count) and not expr.find(exp.Distinct)
                total = await self.query(m, filters, window=period(0)) if additive else []
                diff = int(total[0][0]) - sum(int(r[1]) for r in rows) if total else -1
                if chart == "table":
                    if diff >= 0 and total and int(total[0][0]) > 0:
                        shares = True
                        for row in rows:
                            row.append(f"{int(row[1]) / int(total[0][0]):.1%}")
                elif diff < 0 or not total or not int(total[0][0]):
                    chart = "bar"
                    warnings.append("无法确认可加性或总计为零，改用条形图")
                elif diff:
                    rows.append(["其他", diff])
        if chart == "line" and rows:
            buckets = {}
            for row in rows:
                raw = str(row[0])[:10]
                if "-W" in raw:
                    dt = (
                        datetime.strptime(raw + "-1", "%Y-W%W-%w").date()
                        if b.dialect == "sqlite"
                        else date.fromisoformat(raw + "-1")
                    )
                else:
                    dt = date.fromisoformat(raw)
                buckets[dt] = row[1]
            bucket = f.start
            if f.grain == "week":
                bucket -= timedelta(days=bucket.weekday())
            if f.grain == "month":
                bucket = bucket.replace(day=1)
            rows = []
            while bucket <= f.end:
                rows.append([bucket.isoformat(), buckets.get(bucket)])
                bucket = (
                    shift_period(bucket, 1)
                    if f.grain == "month"
                    else bucket + timedelta(days=7 if f.grain == "week" else 1)
                )
        comparisons = []
        if chart == "kpi" and col and rows:
            for kind in c.options.comparisons:
                prior = period(-12 if kind == "yoy" else -1)
                assert prior
                previous = await self.query(m, filters, window=prior)
                base = previous[0][0] if previous else None
                value = rows[0][0]
                change = None
                ratio = m.agg_type in ("ratio", "rate") or m.unit == "%"
                if value is not None and base is not None and float(base) > 0:
                    change = (float(value) - float(base)) / (1 if ratio else float(base))
                comparisons.append(
                    dict(
                        kind=kind,
                        base_start=str(prior.start),
                        base_end=str(prior.end),
                        base_value=base,
                        change=change,
                        points=ratio,
                        reason="基期缺失或非正" if change is None else "",
                    )
                )
        columns = ([dim.name if dim else "日期"] if group else []) + [m.name]
        columns = [board.public_text(label) for label in columns]
        now = utc_now().isoformat()
        return dict(
            card_key=board.key(c),
            result_ref=uuid4().hex,
            computed_at=now,
            refreshed_at=now,
            applied_keys=(["date"] if col else [])
            + [str(s.key) for s in f.enums if board.enums[s.key].dataset_id == c.dataset_id],
            conditions=([f"{f.start} 至 {f.end}"] if col else []) + labels,
            skipped=skipped,
            chart_spec=dict(
                chart_type=chart,
                x_field=columns[0] if group else None,
                y_fields=[columns[-1]],
                reason="看板配置",
            ),
            columns=columns + (["占比"] if shares else []),
            column_types=(["text"] if group else []) + ["numeric"] + (["text"] if shares else []),
            rows=rows,
            point_refs=[
                uuid4().hex if group and row[0] != "其他" and row[1] is not None else None
                for row in rows
            ],
            comparisons=comparisons,
            truncated=False,
            warnings=warnings,
        )
