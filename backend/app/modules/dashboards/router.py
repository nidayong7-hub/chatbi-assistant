"""Authenticated domain dashboards. All data actions re-resolve the viewer's board."""

from __future__ import annotations

import csv
import io
import json
import re
import time
from datetime import date, timedelta
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ForbiddenError, NotFoundError, ServiceUnavailableError
from app.core.logging import get_request_id
from app.db.base import utc_now
from app.db.models import LLMEgressAudit, QueryTrace, QueryTraceStep
from app.db.session import get_db_session
from app.modules.auth.dependencies import require_operation
from app.modules.chat.router import get_llm_gateway
from app.modules.datasources.resolver import ConnectorResolver, get_connector_resolver
from app.modules.llm_gateway.gateway import LLMGateway
from app.modules.nl2sql.compiler import shift_period
from app.modules.query_guard import UserSecurityContext

from .cache import digest, handoffs, lock_for, options, snapshot
from .layout import Board, Json, invalid, load
from .query import Runner, count_metric, key_for, read
from .schemas import Card, Choices, Drill, Insights, Revision, Run, Save, Snapshot

router = APIRouter(prefix="/dashboards/{domain_id}", tags=["dashboards"])


async def current(
    domain_id: UUID,
    request: Request,
    response: Response,
    ctx: UserSecurityContext = Depends(require_operation("dashboard:read")),
    db: AsyncSession = Depends(get_db_session),
) -> Board:
    response.headers["Cache-Control"] = "no-store"
    return await load(
        db,
        ctx,
        domain_id,
        request.headers.get("authorization", ""),
        write=request.method == "PUT" or request.url.path.endswith(("/reset", "/editor")),
    )


View = Annotated[Board, Depends(current)]
Source = Annotated[ConnectorResolver, Depends(get_connector_resolver)]


@router.get("")
async def board(view: View) -> Json:
    return view.public()


@router.get("/editor")
async def editor(view: View) -> Json:
    return view.public(True)


async def update(view: Board, payload: Revision, request: Request) -> Json:
    await view.save(payload)
    return (
        await load(view.db, view.ctx, view.domain.id, request.headers.get("authorization", ""))
    ).public()


@router.put("")
async def save(view: View, payload: Save, request: Request) -> Json:
    return await update(view, payload, request)


@router.post("/reset")
async def reset(view: View, payload: Revision, request: Request) -> Json:
    return await update(view, payload, request)


@router.get("/metrics/{metric_id}")
async def detail(view: View, metric_id: UUID) -> Json:
    m = view.metrics.get(metric_id)
    if not m or not any(c.metric_id == metric_id for c in view.cards):
        raise NotFoundError("口径不可用")
    obj: Json = dict(
        id=m.id,
        name=view.public_text(m.name),
        unit=m.unit,
        status=m.status,
        version=m.version,
        definition=view.public_text(m.description),
        dimensions=[
            view.public_text(d.name)
            for d in [*view.enums.values(), *view.times.values()]
            if d.dataset_id == m.dataset_id
        ],
    )
    if view.dev:
        obj.update(compute_mode=m.compute_mode, expression_sql=m.expression_sql)
    return obj


_DENIED_CODES = frozenset(
    {
        "OPERATION_FORBIDDEN",
        "DOMAIN_FORBIDDEN",
        "DATASET_FORBIDDEN",
        "DATASOURCE_FORBIDDEN",
        "INVALID_CARD",
        "LAYOUT_STALE",
        "RESULT_EXPIRED",
        "DASHBOARD_RESOURCE_NOT_FOUND",
        "FORBIDDEN",
    }
)


async def _audit_dashboard_op(
    view: Board,
    action: str,
    start: float,
    rows: int,
    error_code: str | None = None,
) -> None:
    """Record dashboard metadata/export audit trace without raw filter values or row data."""
    outcome = (
        "success" if not error_code else ("denied" if error_code in _DENIED_CODES else "error")
    )
    trace = QueryTrace(
        tenant_id=view.ctx.effective_tenant_id,
        request_id=uuid4().hex,
        user_id=view.ctx.user_id,
        access_stamp=view.ctx.stamp,
        question=f"看板{action}",
        caliber_badge="看板",
        track="dashboard",
        guard_status=(
            "blocked" if outcome == "denied" else ("error" if outcome == "error" else "passed")
        ),
        execution_status=outcome,
        row_count=rows,
        duration_ms=int((time.monotonic() - start) * 1000),
        error_code=error_code,
    )
    view.db.add(trace)
    await view.db.flush()
    view.db.add(
        QueryTraceStep(
            query_trace_id=trace.id,
            step_order=1,
            span_kind="CHAIN",
            name=f"看板{action}",
            stage="dashboard",
            status="ok" if outcome == "success" else outcome,
            attributes_json={
                "domain_id": str(view.domain.id),
                "action": action,
                "rows": rows,
                "outcome": outcome,
            },
        )
    )
    await view.db.commit()


@router.post("/filter-options")
async def choices(view: View, payload: Choices, resolver: Source) -> Json:
    start = time.monotonic()
    try:
        selected = view.selection(payload.layout_token, payload.dataset_ids)
        members = view.groups.get(payload.key)
        if not members or not any(b.dataset.id in members for b in selected):
            raise invalid()
        visible_values: set[str] = set()
        for bundle in selected:
            dim = members.get(bundle.dataset.id)
            if not dim:
                continue
            runner = Runner(view, bundle, resolver)
            rows = await runner.query(count_metric(), [], group=dim.column_expr)
            visible_values.update(
                str(r[0])
                for r in rows
                if str(r[0]) in dim.enum_values_json and view.public_text(str(r[0])) == str(r[0])
            )
    except AppError as exc:
        await _audit_dashboard_op(view, "筛选选项", start, 0, exc.code)
        raise
    except Exception as exc:
        await _audit_dashboard_op(view, "筛选选项", start, 0, type(exc).__name__)
        raise
    values = sorted(visible_values)
    items = []
    end = payload.cursor + 50
    tid = view.ctx.effective_tenant_id
    for value in values[payload.cursor : end]:
        ref = uuid4().hex
        options.put(digest(view.token, payload.key, ref, tenant_id=tid), value, tenant_id=tid)
        items.append(dict(ref=ref, label=value))
    await _audit_dashboard_op(view, "筛选选项", start, len(items))
    return dict(items=items, next_cursor=end if len(values) > end else None)


@router.post("/profile")
async def profile(view: View, payload: Run, resolver: Source) -> Json:
    start = time.monotonic()
    try:
        bundles = view.selection(payload.layout_token, payload.filters.dataset_ids)
        tables = {
            (
                b.datasource.id,
                (b.dataset.source_schema or "").strip().lower(),
                b.dataset.source_table.strip().lower(),
            )
            for b in bundles
        }
        statuses = [m.status for b in bundles for m in b.metrics]
        spans = []
        warnings = []
        eligible = 0
        for b in bundles:
            if b.dataset.default_time_column:
                eligible += 1
                try:
                    span = await Runner(view, b, resolver).history(payload.filters)
                    if span:
                        spans.append(span)
                except AppError:
                    warnings.append("部分数据集日期暂不可用")
    except AppError as exc:
        await _audit_dashboard_op(view, "时间概览", start, 0, exc.code)
        raise
    except Exception as exc:
        await _audit_dashboard_op(view, "时间概览", start, 0, type(exc).__name__)
        raise
    await _audit_dashboard_op(view, "时间概览", start, len(spans))
    return dict(
        dataset_count=len(bundles),
        table_count=len(tables),
        earliest=min((x[0] for x in spans), default=None),
        latest=max((x[1] for x in spans), default=None),
        covered=len(spans),
        eligible=eligible,
        certified=statuses.count("certified"),
        draft=statuses.count("draft"),
        scope_label="仅统计你有权查看的数据",
        rls=any(b.rls_rules for b in bundles),
        warnings=warnings,
        computed_at=utc_now(),
    )


def visible(view: Board, payload: Run) -> list[Card]:
    ids = {b.dataset.id for b in view.selection(payload.layout_token, payload.filters.dataset_ids)}
    return [c for c in view.cards if c.dataset_id in ids]


def find(view: Board, payload: Run, key: str) -> Card:
    for c in visible(view, payload):
        if view.key(c) == key:
            return c
    raise NotFoundError("卡片不可用", code="DASHBOARD_RESOURCE_NOT_FOUND")


def _outcome_for(error_code: str | None) -> str:
    if not error_code:
        return "success"
    return "denied" if error_code in _DENIED_CODES else "error"


async def audit(
    view: Board, c: Card, action: str, start: float, rows: int, error: str | None = None
) -> UUID:
    outcome = _outcome_for(error)
    trace = QueryTrace(
        tenant_id=view.ctx.effective_tenant_id,
        access_stamp=view.ctx.stamp,
        id=uuid4(),
        request_id=get_request_id(),
        user_id=view.ctx.user_id,
        dataset_id=c.dataset_id,
        datasource_id=view.bundles[c.dataset_id].datasource.id,
        question="数据看板 · " + action,
        row_count=rows,
        duration_ms=int(1000 * (time.monotonic() - start)),
        guard_status=(
            "blocked" if outcome == "denied" else ("error" if outcome == "error" else "passed")
        ),
        execution_status=outcome,
        error_code=error,
        llm_call_count=0,
    )
    view.db.add(trace)
    await view.db.flush()
    view.db.add(
        QueryTraceStep(
            query_trace_id=trace.id,
            name=action,
            stage="execute",
            status="ok" if outcome == "success" else outcome,
            attributes_json={
                "rows": rows,
                "cache_hit": action == "缓存命中",
                "outcome": outcome,
            },
        )
    )
    await view.db.commit()
    return trace.id


@router.post("/cards/{card_key}/query")
async def query(view: View, card_key: str, payload: Run, resolver: Source) -> Json:
    start = time.monotonic()
    try:
        c = find(view, payload, card_key)
    except AppError as exc:
        await _audit_dashboard_op(view, "查询", start, 0, exc.code)
        raise
    runner = Runner(view, view.bundles[c.dataset_id], resolver)
    key = key_for(view, c, payload)
    tid = view.ctx.effective_tenant_id
    try:
        view.check(c)
        async with lock_for(tid, key):
            data = (
                None
                if payload.force or payload.force_refresh
                else await snapshot(key, tenant_id=tid)
            )
            hit = data is not None
            if data is None:
                data = await runner.card(c, payload.filters)
                await snapshot(key, data, tenant_id=tid)
    except AppError as exc:
        await audit(view, c, "查询", start, 0, exc.code)
        raise
    except Exception as exc:
        await audit(view, c, "查询", start, 0, type(exc).__name__)
        raise
    trace = await audit(view, c, "缓存命中" if hit else "查询", start, len(data["rows"]))
    result = dict(data, cache_hit=hit)
    if view.dev:
        result.update(trace_id=str(trace), sql=runner.sql)
    return result


def cell(value: Any) -> Any:
    if isinstance(value, str) and re.match(r"^\s*[=+@\-\t\r\n]", value):
        return "'" + value
    return value


@router.post("/cards/{card_key}/export")
async def export(view: View, card_key: str, payload: Snapshot) -> Response:
    start = time.monotonic()
    try:
        view.ctx.require("results:export")
        c = find(view, payload, card_key)
        data = await read(view, c, payload, payload.result_ref)
    except AppError as exc:
        await _audit_dashboard_op(view, "导出", start, 0, exc.code)
        raise
    except Exception as exc:
        await _audit_dashboard_op(view, "导出", start, 0, type(exc).__name__)
        raise
    try:
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        for row in [data["columns"], *data["rows"]]:
            writer.writerow(map(cell, row))
        csv_bytes = stream.getvalue().encode("utf-8-sig")
    except Exception as exc:
        await audit(view, c, "导出", start, 0, type(exc).__name__)
        raise
    await audit(view, c, "导出", start, len(data["rows"]))
    return Response(
        csv_bytes,
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="dashboard.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/cards/{card_key}/drill")
async def drill(view: View, card_key: str, payload: Drill, request: Request) -> Json:
    view.ctx.require("chat:ask")
    c = find(view, payload, card_key)
    data = await read(view, c, payload, payload.result_ref)
    conditions = list(data["conditions"])
    if payload.point_ref is not None:
        if not payload.point_ref or payload.point_ref not in data["point_refs"]:
            raise invalid()
        point = data["rows"][data["point_refs"].index(payload.point_ref)][0]
        if c.chart_type == "line":
            grain = payload.filters.grain
            start = date.fromisoformat(point + "-1") if "-W" in point else date.fromisoformat(point)
            end = (
                shift_period(start, 1) - timedelta(days=1)
                if grain == "month"
                else start + timedelta(days=6 if grain == "week" else 0)
            )
            conditions[0] = (
                f"{max(start, payload.filters.start)} 至 {min(end, payload.filters.end)}"
            )
        else:
            name = view.enums[c.options.dimension_ids[0]].name
            conditions = [s for s in conditions if not s.startswith(name + " ")] + [
                name + " " + str(point)
            ]
    prefill = (
        "请分析"
        + "、".join(conditions)
        + "的"
        + view.shell(c)["metric_name"]
        + "变化，按适用维度拆解主要来源。"
    )
    ref = uuid4().hex
    tid = view.ctx.effective_tenant_id
    handoffs.put(
        digest(request.headers.get("authorization", ""), view.ctx.user_id, ref, tenant_id=tid),
        (tid, view.domain.id, c.dataset_id, view.token, prefill),
        120,
        tenant_id=tid,
    )
    return dict(handoff_ref=ref, expires_at=utc_now() + timedelta(seconds=120))


@router.post("/insights")
async def insights(
    view: View, payload: Insights, gateway: LLMGateway | None = Depends(get_llm_gateway)
) -> Json:
    reason = view.reason()
    tid = view.ctx.effective_tenant_id
    if reason:
        view.db.add(
            LLMEgressAudit(
                tenant_id=tid,
                request_id=get_request_id(),
                user_id=view.ctx.user_id,
                provider="dashboard",
                model_name="blocked",
                allowed=False,
                payload_sha256=digest(view.token, tenant_id=tid),
                block_reason=reason,
            )
        )
        await view.db.commit()
        raise ForbiddenError(reason, code="EGRESS_BLOCKED")
    cards = visible(view, payload)
    if len(cards) != len(payload.result_refs):
        raise invalid()
    facts: Json = {}
    sources = []
    for c, ref in zip(cards, payload.result_refs, strict=True):
        data = await read(view, c, payload, ref)
        if not data["rows"] or data["truncated"]:
            raise invalid()
        if c.chart_type == "kpi" and data["rows"][0][0] is not None:
            sources.append(view.key(c))
            facts[f"K{len(sources)}"] = {
                "value": float(data["rows"][0][0]),
                **{x["kind"]: x["change"] for x in data["comparisons"] if x["change"] is not None},
            }
    if not facts:
        raise invalid()
    if not gateway:
        raise ServiceUnavailableError("解读服务未配置", code="INSIGHT_UNAVAILABLE")
    try:
        response = await gateway.chat_completion(
            messages=[
                {
                    "role": "system",
                    "content": "简述汇总数字变化，引用 K 编号，勿推测或使用标记。",
                },
                {"role": "user", "content": json.dumps(facts, allow_nan=False)},
            ],
            domain_id=view.domain.id,
            user_id=view.ctx.user_id,
            tenant_id=tid,
            metadata={"is_aggregated_summary": True},
            dlp_level="L1",
            max_retries=0,
            stage="dashboard_insight",
        )
        text = response.response.content
        ids = set(re.findall(r"K\d+", text))
        if not ids or not ids <= facts.keys() or re.search(r"[<>]|https?://", text):
            raise invalid()
    except Exception as exc:
        await view.db.commit()
        raise ServiceUnavailableError("解读服务暂不可用", code="INSIGHT_UNAVAILABLE") from exc
    await view.db.commit()
    return dict(text=text, source_keys=sources, generated_at=utc_now(), request_id=get_request_id())
