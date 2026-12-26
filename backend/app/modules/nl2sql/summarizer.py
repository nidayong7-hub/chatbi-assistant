"""Local ChartSpec recommendation & rule-template business summarizer (0 LLM calls)."""

from __future__ import annotations

from typing import Any

from app.modules.nl2sql.contracts import ChartSpec, SemanticQuerySpec


def _is_numeric_value(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _is_numeric_type(col_type: str) -> bool:
    t = col_type.lower()
    return any(
        k in t for k in ("int", "float", "double", "decimal", "numeric", "real", "number", "bigint")
    )


def _is_time_column(col_name: str, col_type: str, time_dims: set[str]) -> bool:
    lower_name = col_name.lower()
    lower_type = col_type.lower()
    if lower_name in time_dims:
        return True
    if any(k in lower_type for k in ("date", "time", "timestamp")):
        return True
    return any(k in lower_name for k in ("date", "day", "month", "week", "quarter", "year", "_dt"))


def recommend_chart_spec(
    *,
    columns: list[str],
    column_types: list[str],
    rows: list[list[Any]],
    time_dimensions: set[str] | None = None,
    spec: SemanticQuerySpec | None = None,
) -> ChartSpec:
    """Deterministically recommend the best chart visualization from result shape."""
    if not columns or not rows:
        return ChartSpec(chart_type="table", reason="查询无结果行，展示表格视图。")

    t_dims = {d.lower() for d in (time_dimensions or set())}
    if spec and spec.time_range and spec.time_range.column:
        t_dims.add(spec.time_range.column.split(".")[-1].lower())

    numeric_cols: list[str] = []
    categorical_cols: list[str] = []
    time_cols: list[str] = []

    for idx, col in enumerate(columns):
        ctype = column_types[idx] if idx < len(column_types) else ""
        sample_vals = [r[idx] for r in rows[:20] if idx < len(r) and r[idx] is not None]
        is_num = _is_numeric_type(ctype) or (
            bool(sample_vals) and all(_is_numeric_value(v) for v in sample_vals)
        )
        if _is_time_column(col, ctype, t_dims):
            time_cols.append(col)
        elif is_num:
            numeric_cols.append(col)
        else:
            categorical_cols.append(col)

    # Single row & all numeric -> KPI card
    if len(rows) == 1 and numeric_cols and not categorical_cols and not time_cols:
        return ChartSpec(
            chart_type="kpi",
            y_fields=numeric_cols[:4],
            reason="单行数值指标，适合 KPI 指标卡展示。",
        )

    # Time dimension present + numeric metrics -> Line trend
    if time_cols and numeric_cols:
        return ChartSpec(
            chart_type="line",
            x_field=time_cols[0],
            y_fields=numeric_cols[:3],
            reason="包含时间维度与数值指标，推荐趋势折线图。",
        )

    # Low-cardinality category + single non-negative metric -> Pie
    if categorical_cols and len(numeric_cols) == 1 and 2 <= len(rows) <= 6:
        y_idx = columns.index(numeric_cols[0])
        vals = [r[y_idx] for r in rows if y_idx < len(r) and _is_numeric_value(r[y_idx])]
        if (
            vals
            and all(float(v) >= 0 for v in vals)
            and sum(float(v) for v in vals) > 0
            and len(rows) <= 5
            and any(k in numeric_cols[0].lower() for k in ("share", "ratio", "pct", "rate"))
        ):
            return ChartSpec(
                chart_type="pie",
                x_field=categorical_cols[0],
                y_fields=numeric_cols[:1],
                reason="少类别占比指标，推荐饼图展示构成。",
            )

    # Category + numeric -> Bar
    if categorical_cols and numeric_cols and len(rows) <= 50:
        return ChartSpec(
            chart_type="bar",
            x_field=categorical_cols[0],
            y_fields=numeric_cols[:3],
            reason="维度分组与数值指标对比，推荐柱状图。",
        )

    return ChartSpec(
        chart_type="table",
        x_field=columns[0] if columns else None,
        y_fields=numeric_cols[:3],
        reason="明细或高维结果集，推荐明细表格视图。",
    )


def _fmt_num(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val)):,}"
    return f"{val:,.2f}"


_ID_LIKE_COLUMN_SUFFIXES = (
    "_id",
    "_code",
    "_no",
    "_num",
    "_key",
    "_phone",
    "_mobile",
    "_year",
    "_month",
    "_day",
    "_quarter",
)
_ID_LIKE_COLUMN_NAMES = frozenset(
    {
        "id",
        "code",
        "no",
        "seq",
        "index",
        "idx",
        "year",
        "month",
        "day",
        "quarter",
        "week",
        "phone",
        "mobile",
    }
)


def _is_id_like_column(col_name: str) -> bool:
    norm = col_name.strip().lower()
    return norm in _ID_LIKE_COLUMN_NAMES or norm.endswith(_ID_LIKE_COLUMN_SUFFIXES)


def generate_local_summary(
    *,
    question: str,
    columns: list[str],
    rows: list[list[Any]],
    truncated: bool = False,
    metric_names: list[str] | None = None,
    metric_columns: list[str] | None = None,
    dimension_columns: list[str] | None = None,
    rls_applied: list[str] | None = None,
    no_egress: bool = False,
    is_recompute: bool = False,
    row_limit_note: str | None = None,
) -> str:
    """Build deterministic business summary strictly locally (0 LLM calls, 0 raw rows out)."""
    prefix = (
        "本地规则摘要（免 LLM 重算）"
        if is_recompute
        else "本地规则摘要（已禁用外部 AI 出网）"
        if no_egress
        else "本地规则摘要（明细 0 出网）"
    )

    if not rows:
        return f"{prefix}：针对“{question[:60]}”未查询到匹配记录，请尝试放宽筛选或时间范围。"

    parts: list[str] = [f"{prefix}：共返回 {len(rows):,} 行结果"]

    lower_cols = [c.strip().lower() for c in columns]

    # Locate metric column strictly by alias/name first; never treat ID columns as metrics!
    num_idx: int | None = None
    if metric_columns:
        wanted_metrics = [mc.strip().lower() for mc in metric_columns if mc and mc.strip()]
        for target in wanted_metrics:
            if target in lower_cols:
                candidate = lower_cols.index(target)
                sample = [
                    r[candidate]
                    for r in rows[:30]
                    if candidate < len(r) and r[candidate] is not None
                ]
                if sample and all(_is_numeric_value(v) for v in sample):
                    num_idx = candidate
                    break
    elif metric_names:
        wanted_names = [mn.strip().lower() for mn in metric_names if mn and mn.strip()]
        for target in wanted_names:
            if target in lower_cols:
                candidate = lower_cols.index(target)
                sample = [
                    r[candidate]
                    for r in rows[:30]
                    if candidate < len(r) and r[candidate] is not None
                ]
                if sample and all(_is_numeric_value(v) for v in sample):
                    num_idx = candidate
                    break

    # Locate category column strictly by dimension alias if provided
    cat_idx: int | None = None
    if dimension_columns:
        wanted_dims = [dc.strip().lower() for dc in dimension_columns if dc and dc.strip()]
        for target in wanted_dims:
            if target in lower_cols:
                candidate = lower_cols.index(target)
                if candidate != num_idx:
                    cat_idx = candidate
                    break

    # Safe fallback ONLY when caller did NOT specify explicit metric_columns
    if num_idx is None and not metric_columns:
        for idx, col in enumerate(columns):
            if _is_id_like_column(col):
                continue
            sample = [r[idx] for r in rows[:30] if idx < len(r) and r[idx] is not None]
            if sample and all(_is_numeric_value(v) for v in sample):
                num_idx = idx
                break

    if cat_idx is None:
        for idx, _col in enumerate(columns):
            if idx == num_idx:
                continue
            sample = [r[idx] for r in rows[:30] if idx < len(r) and r[idx] is not None]
            if sample and not all(_is_numeric_value(v) for v in sample):
                cat_idx = idx
                break

    if num_idx is not None:
        if metric_names and metric_columns:
            matched_lower = lower_cols[num_idx]
            m_label = next(
                (
                    mn
                    for mc, mn in zip(metric_columns, metric_names, strict=False)
                    if mc.strip().lower() == matched_lower
                ),
                metric_names[0],
            )
        else:
            m_label = (
                metric_names[0]
                if (metric_names and not metric_columns)
                else (columns[num_idx] if num_idx < len(columns) else "指标")
            )
        numeric_pairs: list[tuple[str, float]] = []
        for r in rows:
            if num_idx >= len(r) or not _is_numeric_value(r[num_idx]):
                continue
            label = str(r[cat_idx]) if (cat_idx is not None and cat_idx < len(r)) else "总计"
            numeric_pairs.append((label, float(r[num_idx])))

        if numeric_pairs:
            total = sum(v for _, v in numeric_pairs)
            avg = total / len(numeric_pairs)
            if len(numeric_pairs) == 1:
                parts.append(f"，{m_label}为 {_fmt_num(numeric_pairs[0][1])}")
            else:
                top_label, top_val = max(numeric_pairs, key=lambda x: x[1])
                low_label, low_val = min(numeric_pairs, key=lambda x: x[1])
                parts.append(
                    f"，{m_label}合计 {_fmt_num(total)}（均值 {_fmt_num(avg)}）；"
                    f"最高为 {top_label}（{_fmt_num(top_val)}），"
                    f"最低为 {low_label}（{_fmt_num(low_val)}）"
                )

    if rls_applied:
        parts.append(f"；已按权限注入 {len(rls_applied)} 条行级过滤规则")
    if truncated:
        parts.append(f"；{row_limit_note or '结果已按安全行数上限截断展示'}")

    return "".join(parts) + "。"
