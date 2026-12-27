"""Deterministic Track 1 compiler: SemanticQuerySpec -> dialect-aware SQL via sqlglot AST."""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

from app.core.errors import BadRequestError
from app.db.models.semantic import BusinessRule, Dataset, Dimension, Metric
from app.modules.nl2sql.contracts import (
    OrderBySpec,
    SemanticFilter,
    SemanticQuerySpec,
    TimeRangeSpec,
)
from app.modules.python_metrics.config import PythonConfig
from app.modules.python_metrics.governance import check_columns
from app.modules.query_guard.rules import normalize_dialect

_SIMPLE_COL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")
_RELATIVE_LAST_DAYS_RE = re.compile(r"^last[_\s]+(\d{1,3})[_\s]*(?:d|day|days)$", re.IGNORECASE)
_RELATIVE_LAST_MONTHS_RE = re.compile(
    r"^last[_\s]+(\d{1,2})[_\s]*(?:m|month|months)$", re.IGNORECASE
)


class SpecCompileError(BadRequestError):
    """Raised when a SemanticQuerySpec cannot be compiled safely to SQL."""

    default_code = "SPEC_COMPILE_ERROR"


@dataclass
class InputQuery:
    sql: str
    period: str
    metrics: list[str]
    columns: list[str]
    max_rows: int
    python: PythonConfig | None = None


@dataclass
class CompiledSpecResult:
    """Output of compiling a Track 1 SemanticQuerySpec to SQL."""

    sql: str
    dialect: str
    table_ref: str
    resolved_metrics: list[str] = field(default_factory=list)
    resolved_metric_names: list[str] = field(default_factory=list)
    resolved_dimensions: list[str] = field(default_factory=list)
    resolved_dimension_names: list[str] = field(default_factory=list)
    applied_rule_codes: list[str] = field(default_factory=list)
    time_column: str | None = None
    inputs: list[InputQuery] = field(default_factory=list)
    order: list[tuple[str, bool]] = field(default_factory=list)
    time_index: int | None = None
    time_bounds: tuple[str | None, str | None] = (None, None)


def _literal_expr(value: Any) -> exp.Expression:
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, (int, float)):
        return exp.Literal.number(value)
    if isinstance(value, datetime):
        return exp.Literal.string(value.date().isoformat())
    if isinstance(value, date):
        return exp.Literal.string(value.isoformat())
    return exp.Literal.string(str(value))


def _parse_expr(sql_expr: str, dialect: str, *, label: str) -> exp.Expression:
    cleaned = sql_expr.strip()
    if not cleaned:
        raise SpecCompileError(f"Empty SQL expression for {label}", code="SPEC_INVALID_EXPR")
    try:
        parsed = sqlglot.parse_one(cleaned, read=dialect)
    except (ParseError, TokenError, ValueError) as exc:
        raise SpecCompileError(
            f"Invalid SQL expression configured for {label}",
            code="SPEC_INVALID_EXPR",
        ) from exc
    return parsed


def _make_table_expr(dataset: Dataset) -> tuple[exp.Table, str]:
    tbl = dataset.source_table.strip()
    schema = (dataset.source_schema or "").strip()
    if schema:
        return exp.table_(tbl, db=schema), f"{schema}.{tbl}"
    return exp.table_(tbl), tbl


def _resolve_relative_dates(expr_text: str, today: date | None = None) -> tuple[date, date]:
    ref = today or date.today()
    norm = expr_text.strip().lower().replace("-", "_")

    if norm in ("today",):
        return ref, ref
    if norm in ("yesterday",):
        y = ref - timedelta(days=1)
        return y, y
    if norm in ("this_month", "mtd"):
        return date(ref.year, ref.month, 1), ref
    if norm in ("last_month", "prev_month"):
        first_this = date(ref.year, ref.month, 1)
        last_prev = first_this - timedelta(days=1)
        return date(last_prev.year, last_prev.month, 1), last_prev
    if norm in ("this_quarter", "qtd"):
        q_start_month = ((ref.month - 1) // 3) * 3 + 1
        return date(ref.year, q_start_month, 1), ref
    if norm in ("this_year", "ytd"):
        return date(ref.year, 1, 1), ref
    if norm in ("q4_ytd",):
        return date(ref.year, 10, 1), ref

    m_days = _RELATIVE_LAST_DAYS_RE.match(norm)
    if m_days:
        n = max(1, min(int(m_days.group(1)), 366))
        return ref - timedelta(days=n - 1), ref

    m_months = _RELATIVE_LAST_MONTHS_RE.match(norm)
    if m_months:
        n = max(1, min(int(m_months.group(1)), 36))
        first_this = date(ref.year, ref.month, 1)
        end = first_this - timedelta(days=1)
        year, month = end.year, end.month
        for _ in range(n - 1):
            month -= 1
            if month == 0:
                month = 12
                year -= 1
        return date(year, month, 1), end

    if norm == "last_week":
        start = ref - timedelta(days=ref.weekday() + 7)
        return start, start + timedelta(days=6)
    if norm == "last_quarter":
        cur_q = (ref.month - 1) // 3
        if cur_q == 0:
            q_year, q_month = ref.year - 1, 10
        else:
            q_year, q_month = ref.year, (cur_q - 1) * 3 + 1
        end_month = q_month + 2
        end_day = calendar.monthrange(q_year, end_month)[1]
        return date(q_year, q_month, 1), date(q_year, end_month, end_day)

    raise SpecCompileError(
        f"Unsupported relative time expression '{expr_text}'",
        code="SPEC_INVALID_TIME_RANGE",
    )


def _date_trunc_expr(col_expr: exp.Expression, granularity: str, dialect: str) -> exp.Expression:
    """Emit dialect-compatible date truncation AST (true quarter grouping across dialects)."""
    if dialect == "sqlite":
        if granularity == "quarter":
            year_part = exp.Anonymous(
                this="STRFTIME",
                expressions=[exp.Literal.string("%Y"), col_expr.copy()],
            )
            month_int = exp.Cast(
                this=exp.Anonymous(
                    this="STRFTIME",
                    expressions=[exp.Literal.string("%m"), col_expr.copy()],
                ),
                to=exp.DataType.build("INTEGER"),
            )
            quarter_num = exp.Cast(
                this=exp.Add(
                    this=exp.IntDiv(
                        this=exp.Paren(
                            this=exp.Sub(this=month_int, expression=exp.Literal.number(1))
                        ),
                        expression=exp.Literal.number(3),
                    ),
                    expression=exp.Literal.number(1),
                ),
                to=exp.DataType.build("TEXT"),
            )
            return exp.DPipe(
                this=exp.DPipe(this=year_part, expression=exp.Literal.string("-Q")),
                expression=quarter_num,
            )
        fmt_map = {
            "hour": "%Y-%m-%d %H:00:00",
            "day": "%Y-%m-%d",
            "week": "%Y-W%W",
            "month": "%Y-%m-01",
            "year": "%Y-01-01",
        }
        fmt = fmt_map.get(granularity, "%Y-%m-%d")
        return exp.Anonymous(
            this="STRFTIME",
            expressions=[exp.Literal.string(fmt), col_expr.copy()],
        )
    if dialect == "mysql":
        if granularity == "quarter":
            return exp.Anonymous(
                this="CONCAT",
                expressions=[
                    exp.Anonymous(this="YEAR", expressions=[col_expr.copy()]),
                    exp.Literal.string("-Q"),
                    exp.Anonymous(this="QUARTER", expressions=[col_expr.copy()]),
                ],
            )
        fmt_map = {
            "hour": "%Y-%m-%d %H:00:00",
            "day": "%Y-%m-%d",
            "week": "%x-W%v",
            "month": "%Y-%m-01",
            "year": "%Y-01-01",
        }
        fmt = fmt_map.get(granularity, "%Y-%m-%d")
        return exp.Anonymous(
            this="DATE_FORMAT",
            expressions=[col_expr.copy(), exp.Literal.string(fmt)],
        )
    return exp.DateTrunc(  # type: ignore[no-untyped-call]
        unit=exp.Literal.string(granularity), this=col_expr.copy()
    )


def _allowed_physical_columns(dataset: Dataset) -> set[str]:
    cols: set[str] = set()
    for item in dataset.columns_json or []:
        if isinstance(item, dict) and item.get("name"):
            cols.add(str(item["name"]).strip().lower())
    return cols


def _build_column_lookup(
    dimensions: list[Dimension],
    dataset: Dataset,
) -> dict[str, exp.Expression]:
    """Build lookup mapping dimension codes, synonyms, aliases, and physical column names."""
    lookup: dict[str, exp.Expression] = {}
    for col_name in _allowed_physical_columns(dataset):
        lookup[col_name] = exp.column(col_name)
    for dim in dimensions:
        if not dim.is_active:
            continue
        expr_text = dim.column_expr.strip()
        col_ast = (
            exp.column(expr_text.split(".")[-1])
            if _SIMPLE_COL_RE.match(expr_text)
            else _parse_expr(expr_text, "postgres", label=f"dimension '{dim.code}'")
        )
        lookup[dim.code.lower()] = col_ast
        lookup[dim.name.lower()] = col_ast
        if _SIMPLE_COL_RE.match(expr_text):
            lookup[expr_text.split(".")[-1].lower()] = col_ast
        for syn in dim.synonyms_json or []:
            if syn and syn.strip():
                lookup[syn.strip().lower()] = col_ast
    return lookup


def _build_metric_lookup(metrics: list[Metric]) -> dict[str, Metric]:
    lookup: dict[str, Metric] = {}
    for m in metrics:
        if not m.is_active:
            continue
        lookup[m.code.lower()] = m
        lookup[m.name.lower()] = m
        meta = m.metadata_json or {}
        aliases = meta.get("aliases")
        if isinstance(aliases, list):
            for a in aliases:
                if a:
                    lookup[str(a).strip().lower()] = m
    return lookup


def _resolve_field_expr(
    field_name: str,
    dim_lookup: dict[str, exp.Expression],
    allowed_cols: set[str],
    dialect: str,
) -> exp.Expression:
    key = field_name.strip().lower()
    bare = key.split(".")[-1]
    if key in dim_lookup:
        return dim_lookup[key].copy()
    if bare in dim_lookup:
        return dim_lookup[bare].copy()
    if allowed_cols and bare not in allowed_cols:
        raise SpecCompileError(
            f"Unknown field or dimension '{field_name}' for dataset",
            code="SPEC_UNKNOWN_FIELD",
        )
    return _parse_expr(bare, dialect, label=f"field '{field_name}'")


def _build_filter_expr(
    flt: SemanticFilter,
    dim_lookup: dict[str, exp.Expression],
    allowed_cols: set[str],
    dialect: str,
) -> exp.Expression:
    col = _resolve_field_expr(flt.field, dim_lookup, allowed_cols, dialect)
    op = flt.op
    val = flt.value

    if op == "is_null":
        return exp.Is(this=col, expression=exp.Null())
    if op == "is_not_null":
        return exp.Not(this=exp.Is(this=col, expression=exp.Null()))
    if op == "eq":
        return exp.EQ(this=col, expression=_literal_expr(val))
    if op == "neq":
        return exp.NEQ(this=col, expression=_literal_expr(val))
    if op == "gt":
        return exp.GT(this=col, expression=_literal_expr(val))
    if op == "gte":
        return exp.GTE(this=col, expression=_literal_expr(val))
    if op == "lt":
        return exp.LT(this=col, expression=_literal_expr(val))
    if op == "lte":
        return exp.LTE(this=col, expression=_literal_expr(val))
    if op == "contains":
        if not isinstance(val, str) or not val.strip():
            raise SpecCompileError("包含匹配需要非空文本", code="SPEC_INVALID_FILTER")
        escaped = val.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        return exp.Escape(
            this=exp.ILike(this=col, expression=exp.Literal.string(f"%{escaped}%")),
            expression=exp.Literal.string("!"),
        )
    if op == "like":
        return exp.Like(this=col, expression=_literal_expr(val))
    if op == "in":
        items = [_literal_expr(v) for v in (val if isinstance(val, list) else [val])]
        return exp.In(this=col, expressions=items)
    if op == "not_in":
        items = [_literal_expr(v) for v in (val if isinstance(val, list) else [val])]
        return exp.Not(this=exp.In(this=col, expressions=items))
    if op == "between":
        low, high = val[0], val[1]
        return exp.Between(this=col, low=_literal_expr(low), high=_literal_expr(high))

    raise SpecCompileError(f"Unsupported filter operator '{op}'", code="SPEC_INVALID_FILTER")


def _format_datetime_literal(dt: datetime) -> str:
    """Format datetime preserving HH:MM:SS (naive ISO space separator for SQL portability)."""
    naive = dt.replace(tzinfo=None) if dt.tzinfo is not None else dt
    return naive.isoformat(sep=" ")


def _build_time_predicates(
    time_range: TimeRangeSpec,
    dim_lookup: dict[str, exp.Expression],
    allowed_cols: set[str],
    dialect: str,
    *,
    today: date | None = None,
) -> tuple[exp.Expression, list[exp.Expression], str | None, str | None]:
    col = _resolve_field_expr(time_range.column, dim_lookup, allowed_cols, dialect)
    preds: list[exp.Expression] = []
    start_val: str | None = None
    end_val: str | None = None

    if time_range.start is not None or time_range.end is not None:
        if time_range.start is not None:
            if isinstance(time_range.start, datetime):
                start_val = _format_datetime_literal(time_range.start)
            else:
                start_val = time_range.start.isoformat()
            preds.append(exp.GTE(this=col.copy(), expression=exp.Literal.string(start_val)))
        if time_range.end is not None:
            if isinstance(time_range.end, datetime):
                end_val = _format_datetime_literal(time_range.end)
                preds.append(exp.LTE(this=col.copy(), expression=exp.Literal.string(end_val)))
            else:
                end_val = time_range.end.isoformat()
                next_day = (time_range.end + timedelta(days=1)).isoformat()
                preds.append(exp.LT(this=col.copy(), expression=exp.Literal.string(next_day)))
    elif time_range.relative:
        d_start, d_end = _resolve_relative_dates(time_range.relative, today=today)
        start_val = d_start.isoformat()
        end_val = d_end.isoformat()
        next_day = (d_end + timedelta(days=1)).isoformat()
        preds.append(exp.GTE(this=col.copy(), expression=exp.Literal.string(start_val)))
        preds.append(exp.LT(this=col.copy(), expression=exp.Literal.string(next_day)))

    return col, preds, start_val, end_val


def _pre_filter(text: str, dialect: str, allowed: set[str]) -> exp.Expression:
    if ";" in text:
        raise SpecCompileError("前置过滤只能包含一个条件表达式", code="PYTHON_FILTER")
    predicate = _parse_expr(text, dialect, label="Python pre-filter")
    allowed_types = (
        exp.Column,
        exp.Identifier,
        exp.Literal,
        exp.Null,
        exp.Boolean,
        exp.Paren,
        exp.And,
        exp.Or,
        exp.Not,
        exp.EQ,
        exp.NEQ,
        exp.GT,
        exp.GTE,
        exp.LT,
        exp.LTE,
        exp.In,
        exp.Between,
        exp.Like,
        exp.Is,
        exp.Neg,
    )
    if (
        any(not isinstance(node, allowed_types) or node.comments for node in predicate.walk())
        or not predicate.find(exp.Column)
        or any(c.table or c.name.lower() not in allowed for c in predicate.find_all(exp.Column))
    ):
        raise SpecCompileError("前置过滤仅允许物理列与常量比较", code="PYTHON_FILTER")
    return exp.Paren(this=predicate)


def shift_period(value: date, months: int, *, end: bool = False) -> date:
    year, m = divmod(value.year * 12 + value.month - 1 + months, 12)
    last = calendar.monthrange(year, m + 1)[1]
    full = end and value.day == calendar.monthrange(value.year, value.month)[1]
    return value.replace(year=year, month=m + 1, day=last if full else min(value.day, last))


def compile_semantic_spec(
    spec: SemanticQuerySpec,
    *,
    dataset: Dataset,
    metrics: list[Metric],
    dimensions: list[Dimension],
    business_rules: list[BusinessRule] | None = None,
    dialect: str = "postgres",
    today: date | None = None,
    apply_default_rules: bool = True,
    _period: str = "current",
) -> CompiledSpecResult:
    """Deterministically compile a validated SemanticQuerySpec into dialect-specific SQL."""
    target_dialect = normalize_dialect(dialect)
    table_expr, table_ref = _make_table_expr(dataset)
    allowed_cols = _allowed_physical_columns(dataset)
    dim_lookup = _build_column_lookup(dimensions, dataset)
    metric_lookup = _build_metric_lookup(metrics)
    dim_by_code = {d.code.lower(): d for d in dimensions if d.is_active}

    select_exprs: list[exp.Expression] = []
    group_exprs: list[exp.Expression] = []
    alias_set: dict[str, exp.Expression] = {}
    resolved_dim_codes: list[str] = []
    resolved_dim_names: list[str] = []
    resolved_metric_codes: list[str] = []
    resolved_metric_names: list[str] = []

    time_col_name: str | None = None
    time_bounds: tuple[str | None, str | None] = (None, None)
    time_granularity: str | None = spec.time_range.granularity if spec.time_range else None
    time_col_key = (
        spec.time_range.column.split(".")[-1].lower()
        if spec.time_range and spec.time_range.column
        else (dataset.default_time_column.lower() if dataset.default_time_column else None)
    )

    time_index = None
    python_metrics: dict[str, PythonConfig] = {}
    # 1. Dimensions -> SELECT + GROUP BY
    for raw_dim in spec.dimensions:
        key = raw_dim.strip().lower()
        bare = key.split(".")[-1]
        dim_obj = dim_by_code.get(key) or dim_by_code.get(bare)
        if dim_obj is not None:
            alias_name = dim_obj.code
            col_ast = _parse_expr(
                dim_obj.column_expr, target_dialect, label=f"dimension '{dim_obj.code}'"
            )
            is_time = dim_obj.is_time_dimension or (
                time_col_key is not None and bare == time_col_key
            )
            resolved_dim_codes.append(dim_obj.code)
            resolved_dim_names.append(dim_obj.name)
        else:
            col_ast = _resolve_field_expr(raw_dim, dim_lookup, allowed_cols, target_dialect)
            alias_name = bare
            is_time = time_col_key is not None and bare == time_col_key
            resolved_dim_codes.append(alias_name)
            resolved_dim_names.append(alias_name)

        if is_time and dim_obj is not None:
            time_granularity = time_granularity or dim_obj.default_time_granularity
            allowed = dim_obj.allowed_granularities_json
            if allowed and time_granularity and time_granularity not in allowed:
                raise SpecCompileError("该时间维度不支持所选粒度", code="SPEC_TIME_GRAIN")
        if is_time and spec.comparisons:
            if time_index is not None or time_granularity not in {"day", "month"}:
                raise SpecCompileError("同环比时间序列请按日或月分组", code="SPEC_PERIOD_GRAIN")
            time_index = len(group_exprs)
        if is_time and time_granularity:
            col_ast = _date_trunc_expr(col_ast, time_granularity, target_dialect)

        aliased = exp.alias_(col_ast, alias_name)
        select_exprs.append(aliased)
        alias_set[alias_name.lower()] = exp.column(alias_name)
        alias_set[bare] = exp.column(alias_name)
        group_exprs.append(col_ast.copy())

    dim_count = len(select_exprs)
    # 2. Metrics -> SELECT
    for raw_metric in spec.metrics:
        key = raw_metric.strip().lower()
        bare = key.split(".")[-1]
        metric_obj = metric_lookup.get(key) or metric_lookup.get(bare)
        if metric_obj is not None:
            if metric_obj.compute_mode == "python":
                if metric_obj.status != "certified":
                    raise SpecCompileError("Python 指标尚未认证", code="PYTHON_NOT_CERTIFIED")
                config = PythonConfig.model_validate(metric_obj.python_config)
                check_columns(metric_obj.code, config, dataset.columns_json)
                python_metrics[metric_obj.code] = config
            else:
                expr_ast = _parse_expr(
                    metric_obj.expression_sql, target_dialect, label=metric_obj.code
                )
            alias_name = metric_obj.code
            resolved_metric_codes.append(metric_obj.code)
            resolved_metric_names.append(metric_obj.name)
        else:
            # Allow raw physical column only when registered on dataset columns_json
            if allowed_cols and bare not in allowed_cols:
                raise SpecCompileError(
                    f"Unknown metric '{raw_metric}' for dataset '{dataset.code}'",
                    code="SPEC_UNKNOWN_METRIC",
                )
            expr_ast = exp.Sum(this=exp.column(bare))
            alias_name = bare
            resolved_metric_codes.append(alias_name)
            resolved_metric_names.append(alias_name)

        if alias_name not in python_metrics:
            select_exprs.append(exp.alias_(expr_ast, alias_name))
        alias_set[alias_name.lower()] = exp.column(alias_name)
        alias_set[bare] = exp.column(alias_name)

    names = [*resolved_dim_codes, *resolved_metric_codes]
    if len(set(n.lower() for n in names)) != len(names):
        raise SpecCompileError("重复输出字段", code="SPEC_DUPLICATE_OUTPUT")
    if not select_exprs and not python_metrics:
        raise SpecCompileError(
            "SemanticQuerySpec produced no SELECT expressions",
            code="SPEC_EMPTY_SELECT",
        )

    # 3. WHERE predicates (default business rules + time range + explicit filters)
    where_preds: list[exp.Expression] = []
    applied_rule_codes: list[str] = []

    if apply_default_rules and business_rules:
        for rule in sorted(business_rules, key=lambda r: r.priority):
            if not rule.is_active or rule.rule_type != "default_filter" or not rule.sql_expr:
                continue
            if rule.dataset_id is not None and rule.dataset_id != dataset.id:
                continue
            try:
                rule_ast = _parse_expr(
                    rule.sql_expr,
                    target_dialect,
                    label=f"business rule '{rule.code or rule.title}'",
                )
                # Ensure default filter only references valid columns if columns_json populated
                if allowed_cols:
                    unknown = [
                        c.name
                        for c in rule_ast.find_all(exp.Column)
                        if c.name.lower() not in allowed_cols
                    ]
                    if unknown:
                        continue
                where_preds.append(exp.Paren(this=rule_ast))
                applied_rule_codes.append(rule.code or rule.title)
            except SpecCompileError:
                continue

    if spec.time_range is not None:
        _, t_preds, t_start, t_end = _build_time_predicates(
            spec.time_range, dim_lookup, allowed_cols, target_dialect, today=today
        )
        where_preds.extend(t_preds)
        time_col_name = spec.time_range.column
        time_bounds = (t_start, t_end)

    for flt in spec.filters:
        where_preds.append(_build_filter_expr(flt, dim_lookup, allowed_cols, target_dialect))

    # The fixed Share window is evaluated before ORDER BY and LIMIT.
    post = bool(python_metrics or spec.comparisons or _period != "current")
    suffixes = [*spec.comparisons, *(["share"] if spec.share else [])]
    for suffix in suffixes:
        for idx, code in enumerate(resolved_metric_codes):
            output = f"{code}_{suffix}"
            if output.lower() in alias_set:
                raise SpecCompileError("派生列与已有列冲突", code="SPEC_DUPLICATE_OUTPUT")
            alias_set[output.lower()] = exp.column(output)
            if not post:
                base = select_exprs[dim_count + idx].this
                total = exp.Window(this=exp.Sum(this=base.copy()))
                ratio = exp.Div(
                    this=exp.Mul(
                        this=exp.Literal.number("1.0"), expression=exp.Paren(this=base.copy())
                    ),
                    expression=exp.Nullif(this=total, expression=exp.Literal.number(0)),
                )
                select_exprs.append(exp.alias_(ratio, output))

    # 4. Assemble SELECT AST
    query = exp.Select(expressions=select_exprs).from_(table_expr)
    if where_preds:
        combined: exp.Expression = where_preds[0]
        for pred in where_preds[1:]:
            combined = exp.And(this=combined, expression=pred)
        query = query.where(combined)

    if group_exprs and resolved_metric_codes:
        query = query.group_by(*group_exprs)

    # 5. ORDER BY
    order_items: list[exp.Expression] = []
    order: list[tuple[str, bool]] = []
    sorts = list(spec.order_by)
    if spec.top_n:
        if not sorts:
            sorts.append(OrderBySpec(field=resolved_metric_codes[0]))
        sorts.extend(
            OrderBySpec(field=d, direction="asc")
            for d in resolved_dim_codes
            if d not in {s.field for s in sorts}
        )
    for ob in sorts:
        ob_key = ob.field.strip().lower()
        ob_bare = ob_key.split(".")[-1]
        if ob_key in alias_set:
            target = alias_set[ob_key].copy()
        elif ob_bare in alias_set:
            target = alias_set[ob_bare].copy()
        else:
            if post or spec.top_n:
                raise SpecCompileError("排序必须使用已选择的字段", code="SPEC_INVALID_ORDER")
            target = _resolve_field_expr(ob.field, dim_lookup, allowed_cols, target_dialect)
        order.append((target.name, ob.direction == "desc"))
        order_items.append(exp.Ordered(this=target, desc=(ob.direction == "desc")))
    inputs: list[InputQuery] = []
    if not post:
        if order_items:
            query = query.order_by(*order_items)
        sql_text = query.limit(spec.top_n or spec.limit).sql(dialect=target_dialect)
    else:
        # Every input must be complete before merging or applying TopN.
        sql_codes = [c for c in resolved_metric_codes if c not in python_metrics]
        if sql_codes:
            inputs.append(
                InputQuery(
                    query.limit(100000).sql(dialect=target_dialect),
                    _period,
                    sql_codes,
                    [*resolved_dim_codes, *sql_codes],
                    99999,
                )
            )
        for metric_code, config in python_metrics.items():
            projections = [p.copy() for p in select_exprs[:dim_count]]
            columns = list(resolved_dim_codes)
            grouped = [g.copy() for g in group_exprs]
            for dep in config.dependencies:
                if dep in columns:
                    if dep in config.pre_aggregate or group_exprs[columns.index(dep)] != exp.column(
                        dep
                    ):
                        raise SpecCompileError(
                            "依赖列与分组别名冲突", code="PYTHON_COLUMN_CONFLICT"
                        )
                    continue
                col = exp.column(dep)
                agg = config.pre_aggregate.get(dep)
                if agg:
                    projections.append(exp.alias_(exp.func(agg, col), dep))
                else:
                    projections.append(col)
                    grouped.append(col.copy())
                columns.append(dep)
            source = query.copy()
            source.set("expressions", projections)
            source.set("group", None)
            if config.pre_filter:
                source = source.where(_pre_filter(config.pre_filter, target_dialect, allowed_cols))
            if config.pre_aggregate and grouped:
                source = source.group_by(*grouped)
            inputs.append(
                InputQuery(
                    source.limit(config.max_input_rows + 1).sql(dialect=target_dialect),
                    _period,
                    [metric_code],
                    columns,
                    config.max_input_rows,
                    config,
                )
            )
        sql_text = inputs[0].sql
        if spec.time_range and spec.comparisons:
            start, end = time_bounds
            if not start or not end:
                raise SpecCompileError("同环比需要完整起止时间", code="SPEC_PERIOD_BOUNDS")
            for period in spec.comparisons:
                months = -12 if period == "yoy" else -1
                prior = TimeRangeSpec(
                    column=spec.time_range.column,
                    granularity=time_granularity,
                    start=shift_period(
                        datetime.fromisoformat(start)
                        if len(start) > 10
                        else date.fromisoformat(start),
                        months,
                    ),
                    end=shift_period(
                        datetime.fromisoformat(end) if len(end) > 10 else date.fromisoformat(end),
                        months,
                        end=start[8:10] == "01" and len(end) == 10,
                    ),
                )
                baseline = spec.model_copy(
                    update={
                        "comparisons": [],
                        "share": False,
                        "time_range": prior,
                        "top_n": None,
                        "order_by": [],
                    }
                )
                inputs.extend(
                    compile_semantic_spec(
                        baseline,
                        dataset=dataset,
                        metrics=metrics,
                        dimensions=dimensions,
                        business_rules=business_rules,
                        dialect=target_dialect,
                        apply_default_rules=apply_default_rules,
                        _period=period,
                    ).inputs
                )
    return CompiledSpecResult(
        sql=sql_text,
        inputs=inputs,
        order=order,
        time_index=time_index,
        dialect=target_dialect,
        table_ref=table_ref,
        resolved_metrics=resolved_metric_codes,
        resolved_metric_names=resolved_metric_names,
        resolved_dimensions=resolved_dim_codes,
        resolved_dimension_names=resolved_dim_names,
        applied_rule_codes=applied_rule_codes,
        time_column=time_col_name,
        time_bounds=time_bounds,
    )
