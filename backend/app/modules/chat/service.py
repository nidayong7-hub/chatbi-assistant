"""Chat service: session CRUD, 0-LLM deterministic recompute, feedback, & safe CSV/JSON export."""

from __future__ import annotations

import csv
import io
import json
import time
import uuid
from typing import Any

from sqlalchemy import select

from app.core.errors import (
    AppError,
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.core.logging import get_request_id
from app.db.models.audit import QueryTrace, QueryTraceStep
from app.db.models.chat import ChatMessage, ChatSession
from app.db.models.datasources import UploadedFile
from app.db.models.eval import UserFeedback
from app.modules.audit.projection import can_view_dev_trace
from app.modules.chat.repository import ChatRepository
from app.modules.chat.schemas import (
    ChatFeedbackRequest,
    CreateChatSessionRequest,
    RecomputeResponse,
    RecomputeRowItem,
    UpdateChatSessionRequest,
)
from app.modules.nl2sql.compiler import compile_semantic_spec
from app.modules.nl2sql.contracts import SemanticQuerySpec
from app.modules.nl2sql.execution import execute_inputs, guard_inputs
from app.modules.nl2sql.orchestrator import ConnectorResolver
from app.modules.nl2sql.policy_loader import (
    resolve_dataset_bundle,
    resolve_domain_by_key_or_id,
)
from app.modules.nl2sql.summarizer import generate_local_summary, recommend_chart_spec
from app.modules.query_guard import QueryGuardError, SqlGlotQueryGuardrail, UserSecurityContext

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe_csv_cell(value: Any) -> str:
    """Neutralize spreadsheet formula injection (CWE-1236) on exported CSV cells."""
    if value is None:
        return ""
    s = str(value)
    if s and s[0] in _CSV_FORMULA_PREFIXES:
        return "'" + s
    return s


def _normalize_scalar(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    return str(v)


def _as_float(v: Any) -> float:
    if isinstance(v, bool):
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _sanitize_message_metadata(
    metadata: dict[str, Any],
    *,
    include_dev: bool,
) -> dict[str, Any]:
    if include_dev:
        return metadata
    # Strip internal SQL/spec fields for non-privileged callers (fail-closed)
    blocked_keys = {"guarded_sql", "spec", "sql_preview", "generated_sql"}
    return {k: v for k, v in metadata.items() if k not in blocked_keys}


class ChatService:
    def __init__(
        self,
        *,
        repo: ChatRepository,
        connector_resolver: ConnectorResolver,
        guardrail: SqlGlotQueryGuardrail | None = None,
    ) -> None:
        self._repo = repo
        self._connector_resolver = connector_resolver
        self._guardrail = guardrail or SqlGlotQueryGuardrail()

    # ------------------------------------------------------------------
    # Sessions & Messages
    # ------------------------------------------------------------------
    async def create_session(
        self,
        payload: CreateChatSessionRequest,
        user_ctx: UserSecurityContext,
    ) -> ChatSession:
        domain_id = payload.domain_id
        dataset_id = payload.dataset_id
        if dataset_id is not None:
            ds_bundle = await resolve_dataset_bundle(
                self._repo.session,
                user_ctx=user_ctx,
                dataset_id=dataset_id,
                require_datasource_ready=False,
            )
            dataset_id = ds_bundle.dataset.id
            if domain_id is None:
                domain_id = ds_bundle.domain.id
        if domain_id is None and payload.domain:
            dom = await resolve_domain_by_key_or_id(
                self._repo.session, domain_code=payload.domain, user_ctx=user_ctx
            )
            if dom is not None:
                domain_id = dom.id
        elif domain_id is not None:
            await resolve_domain_by_key_or_id(
                self._repo.session, domain_id=domain_id, user_ctx=user_ctx
            )

        if payload.uploaded_file_id is not None:
            uf = (
                await self._repo.session.execute(
                    select(UploadedFile).where(
                        UploadedFile.id == payload.uploaded_file_id,
                        UploadedFile.tenant_id == user_ctx.effective_tenant_id,
                    )
                )
            ).scalar_one_or_none()
            if uf is None:
                raise NotFoundError("Uploaded file not found", code="FILE_NOT_FOUND")
            if uf.owner_id != user_ctx.user_id and not user_ctx.permits("governance:manage"):
                raise ForbiddenError("You do not have access to this file", code="FILE_FORBIDDEN")

        sess = await self._repo.create_session(
            tenant_id=user_ctx.effective_tenant_id,
            user_id=user_ctx.user_id,
            title=payload.title.strip(),
            domain_id=domain_id,
            dataset_id=dataset_id,
            uploaded_file_id=payload.uploaded_file_id,
        )
        await self._repo.commit()
        await self._repo.refresh(sess)
        return sess

    async def list_sessions(
        self,
        user_ctx: UserSecurityContext,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ChatSession]:
        scoped_user = user_ctx.user_id
        return await self._repo.list_sessions(
            tenant_id=user_ctx.effective_tenant_id,
            user_id=scoped_user,
            limit=limit,
            offset=offset,
        )

    async def get_owned_session(
        self,
        session_id: uuid.UUID,
        user_ctx: UserSecurityContext,
    ) -> ChatSession:
        sess = await self._repo.get_session_by_id(
            session_id, tenant_id=user_ctx.effective_tenant_id
        )
        if sess is None:
            raise NotFoundError("Chat session not found", code="SESSION_NOT_FOUND")
        if sess.user_id != user_ctx.user_id:
            raise ForbiddenError("You do not have access to this chat session", code="FORBIDDEN")
        if sess.dashboard_locked:
            if sess.user_id != user_ctx.user_id or not sess.domain_id or not sess.dataset_id:
                raise ForbiddenError("看板会话不可用", code="SESSION_SCOPE_LOCKED")
            bundle = await resolve_dataset_bundle(
                self._repo.session,
                user_ctx=user_ctx,
                dataset_id=sess.dataset_id,
                require_datasource_ready=True,
            )
            if bundle.domain.id != sess.domain_id or not bundle.datasource.is_read_only:
                raise ForbiddenError("会话范围已变化", code="SESSION_SCOPE_LOCKED")
        return sess

    async def update_session(
        self,
        session_id: uuid.UUID,
        payload: UpdateChatSessionRequest,
        user_ctx: UserSecurityContext,
    ) -> ChatSession:
        sess = await self.get_owned_session(session_id, user_ctx)
        if payload.title is not None:
            sess.title = payload.title.strip()
        if payload.status is not None:
            sess.status = payload.status
        await self._repo.commit()
        await self._repo.refresh(sess)
        return sess

    async def delete_session(
        self,
        session_id: uuid.UUID,
        user_ctx: UserSecurityContext,
    ) -> None:
        sess = await self.get_owned_session(session_id, user_ctx)
        await self._repo.delete_session(sess)
        await self._repo.commit()

    async def list_messages(
        self,
        session_id: uuid.UUID,
        user_ctx: UserSecurityContext,
        *,
        limit: int = 100,
    ) -> list[ChatMessage]:
        await self.get_owned_session(session_id, user_ctx)
        include_dev = can_view_dev_trace(user_ctx)
        msgs = await self._repo.list_messages(session_id, limit=limit)

        for m in msgs:
            # Detach so redaction never mutates the stored conversation.
            self._repo.session.expunge(m)
            meta = dict(m.metadata_json or {})
            if m.role != "user" and meta.get("access_stamp") != user_ctx.stamp:
                m.content = "权限版本已变化，请重新问数。"
                m.query_trace_id = None
                meta = {}
            meta.pop("access_stamp", None)
            m.metadata_json = _sanitize_message_metadata(meta, include_dev=include_dev)
        return msgs

    async def get_owned_message(
        self,
        message_id: uuid.UUID,
        user_ctx: UserSecurityContext,
    ) -> ChatMessage:
        msg = await self._repo.get_message_by_id(message_id)
        if msg is None:
            raise NotFoundError("Chat message not found", code="MESSAGE_NOT_FOUND")
        await self.get_owned_session(msg.session_id, user_ctx)
        return msg

    # ------------------------------------------------------------------
    # 0-LLM Deterministic Recompute (strictly zero LLM calls!)
    # ------------------------------------------------------------------
    async def recompute_spec(
        self,
        spec: SemanticQuerySpec,
        user_ctx: UserSecurityContext,
        dataset_id: uuid.UUID | None = None,
    ) -> RecomputeResponse:
        """Compile SemanticQuerySpec -> QueryGuardrail -> execute with GUARANTEED 0 LLM calls."""
        t_total = time.perf_counter()
        req_id = get_request_id()
        include_dev = can_view_dev_trace(user_ctx)

        bundle = await resolve_dataset_bundle(
            self._repo.session,
            user_ctx=user_ctx,
            dataset_ref=spec.dataset,
            dataset_id=dataset_id,
            require_datasource_ready=True,
        )

        private = any(
            d.value_mode == "open_entity"
            or d.no_egress
            or d.is_sensitive
            or len(d.enum_values_json or []) > 50
            for d in bundle.dimensions
            if any(
                f.field.split(".")[-1].casefold()
                in {d.code.casefold(), d.column_expr.split(".")[-1].casefold()}
                for f in spec.filters
            )
        )
        public_spec = None if private else spec.model_dump(mode="json")

        def visible(sql: str) -> str:
            return "[已隐藏本地筛选条件]" if private else sql

        # Step 1: Deterministic AST compilation (0 LLM)
        t_comp = time.perf_counter()
        compiled = compile_semantic_spec(
            spec,
            dataset=bundle.dataset,
            metrics=bundle.metrics,
            dimensions=bundle.dimensions,
            business_rules=bundle.business_rules,
            dialect=bundle.dialect,
        )
        comp_ms = max(0, int((time.perf_counter() - t_comp) * 1000))

        # Step 2: Mandatory QueryGuardrail (read-only + RLS + CLS + LIMIT)
        guard_cfg = bundle.build_guard_config(max_rows=spec.top_n or spec.limit)
        t_gr = time.perf_counter()
        try:
            inputs = guard_inputs(compiled, bundle, user_ctx, self._guardrail)
            guarded = (
                inputs[0]
                if inputs
                else self._guardrail.validate_and_rewrite(
                    compiled.sql,
                    user_ctx=user_ctx,
                    dataset_cfg=guard_cfg,
                    source_dialect=bundle.dialect,
                )
            )
            gr_ms = max(0, int((time.perf_counter() - t_gr) * 1000))
        except QueryGuardError as exc:
            gr_ms = max(0, int((time.perf_counter() - t_gr) * 1000))
            trace = QueryTrace(
                tenant_id=user_ctx.effective_tenant_id,
                access_stamp=user_ctx.stamp,
                request_id=req_id,
                user_id=user_ctx.user_id,
                dataset_id=bundle.dataset.id,
                datasource_id=bundle.datasource.id,
                question=f"[免 LLM 重算] {spec.dataset} / {', '.join(spec.metrics)}",
                track="track1_spec",
                caliber_badge="certified",
                spec_json=public_spec,
                generated_sql=visible(compiled.sql),
                guarded_sql=None,
                dialect=bundle.dialect,
                guard_status="blocked",
                guard_notes_json=[exc.reason_code],
                execution_status="blocked",
                row_count=0,
                duration_ms=max(0, int((time.perf_counter() - t_total) * 1000)),
                llm_call_count=0,
                is_recompute=True,
                error_code=exc.reason_code,
                error_message="Query blocked by AST security guardrail",
            )
            self._repo.session.add(trace)
            await self._repo.session.flush()
            self._repo.session.add(
                QueryTraceStep(
                    query_trace_id=trace.id,
                    span_kind="GUARDRAIL",
                    step_order=1,
                    name="sqlglot AST 安全校验与 RLS/CLS 改写（重算拦截）",
                    stage="guardrail",
                    status="blocked",
                    start_offset_ms=comp_ms,
                    duration_ms=gr_ms,
                    summary=f"Blocked: {exc.reason_code}",
                    before_sql=visible(compiled.sql),
                    error_code=exc.reason_code,
                )
            )
            await self._repo.commit()
            raise

        # Step 3: Execute on read-only datasource connector
        connector = self._connector_resolver(bundle.datasource)
        t_db = time.perf_counter()
        spans: list[QueryTraceStep] = []
        try:
            qres = (
                await execute_inputs(
                    compiled, spec, bundle, connector, inputs, spans, comp_ms + gr_ms
                )
                if inputs
                else await connector.execute_sync(
                    guarded.guarded_sql,
                    timeout_seconds=min(bundle.datasource.default_timeout_seconds, 30),
                    max_rows=guarded.enforced_limit,
                )
            )
            db_ms = max(0, int((time.perf_counter() - t_db) * 1000))
        except Exception as exc:
            db_ms = max(0, int((time.perf_counter() - t_db) * 1000))
            total_ms = max(0, int((time.perf_counter() - t_total) * 1000))
            trace = QueryTrace(
                tenant_id=user_ctx.effective_tenant_id,
                access_stamp=user_ctx.stamp,
                request_id=req_id,
                user_id=user_ctx.user_id,
                dataset_id=bundle.dataset.id,
                datasource_id=bundle.datasource.id,
                question=f"[免 LLM 重算] {spec.dataset} / {', '.join(spec.metrics)}",
                track="track1_spec",
                caliber_badge="certified",
                spec_json=public_spec,
                generated_sql=visible(compiled.sql),
                guarded_sql=visible(guarded.guarded_sql),
                dialect=bundle.dialect,
                guard_status="pass",
                guard_notes_json=guarded.applied_rls_policies + guarded.warnings,
                execution_status="failed",
                row_count=0,
                duration_ms=total_ms,
                llm_call_count=0,
                is_recompute=True,
                error_code=exc.code
                if inputs and isinstance(exc, AppError)
                else "QUERY_EXECUTION_FAILED",
                error_message=f"Recompute execution failed ({type(exc).__name__})",
            )
            self._repo.session.add(trace)
            await self._repo.session.flush()
            for i, span in enumerate(spans, start=1):
                span.query_trace_id = trace.id
                span.step_order = i
                self._repo.session.add(span)
            await self._repo.commit()
            if inputs and isinstance(exc, AppError):
                raise
            raise ServiceUnavailableError(
                "Query execution failed on target datasource",
                code="QUERY_EXECUTION_FAILED",
            ) from exc

        safe_rows = [[_normalize_scalar(v) for v in row] for row in qres.rows]
        time_dims = {d.code for d in bundle.dimensions if d.is_time_dimension}
        chart_spec = recommend_chart_spec(
            columns=qres.columns,
            column_types=qres.column_types,
            rows=safe_rows,
            time_dimensions=time_dims,
            spec=spec,
        )
        summary_text = generate_local_summary(
            question=f"{', '.join(compiled.resolved_metric_names)}",
            columns=qres.columns,
            rows=safe_rows,
            truncated=qres.truncated,
            metric_names=compiled.resolved_metric_names or None,
            metric_columns=compiled.resolved_metrics or None,
            dimension_columns=compiled.resolved_dimensions or None,
            rls_applied=guarded.applied_rls_policies,
            no_egress=bundle.no_egress,
            is_recompute=True,
        )

        total_ms = max(1, int((time.perf_counter() - t_total) * 1000))
        trace = QueryTrace(
            tenant_id=user_ctx.effective_tenant_id,
            access_stamp=user_ctx.stamp,
            request_id=req_id,
            user_id=user_ctx.user_id,
            dataset_id=bundle.dataset.id,
            datasource_id=bundle.datasource.id,
            question=f"[免 LLM 重算] {spec.dataset} / {', '.join(spec.metrics)}",
            track="track1_spec",
            caliber_badge="certified",
            spec_json=public_spec,
            generated_sql=visible(compiled.sql),
            guarded_sql=visible(guarded.guarded_sql),
            dialect=bundle.dialect,
            guard_status="pass",
            guard_notes_json=[
                *(f"RLS:{p}" for p in guarded.applied_rls_policies),
                *(f"CLS:{c}" for c in guarded.applied_cls_columns),
                *guarded.warnings,
            ],
            execution_status="completed",
            row_count=qres.row_count,
            duration_ms=total_ms,
            llm_call_count=0,
            is_recompute=True,
        )
        self._repo.session.add(trace)
        await self._repo.session.flush()

        self._repo.session.add_all(
            [
                QueryTraceStep(
                    query_trace_id=trace.id,
                    span_kind="CHAIN",
                    step_order=1,
                    name="SemanticQuerySpec 确定性重编 SQL（0 次 LLM）",
                    stage="compile",
                    status="ok",
                    start_offset_ms=0,
                    duration_ms=comp_ms,
                    summary=f"dialect={bundle.dialect} · rules={compiled.applied_rule_codes}",
                    after_sql=visible(compiled.sql),
                    attributes_json={"llm_call_count": 0, "is_recompute": True},
                ),
                QueryTraceStep(
                    query_trace_id=trace.id,
                    span_kind="GUARDRAIL",
                    step_order=2,
                    name="sqlglot AST 安全校验与 RLS/CLS 改写",
                    stage="guardrail",
                    status="ok",
                    start_offset_ms=comp_ms,
                    duration_ms=gr_ms,
                    summary=(
                        f"RLS={len(guarded.applied_rls_policies)} · "
                        f"CLS={len(guarded.applied_cls_columns)}"
                    ),
                    before_sql=visible(compiled.sql),
                    after_sql=visible(guarded.guarded_sql),
                    attributes_json={"enforced_limit": guarded.enforced_limit},
                ),
                QueryTraceStep(
                    query_trace_id=trace.id,
                    span_kind="DB",
                    step_order=3,
                    name="只读数据源执行重算查询",
                    stage="execute",
                    status="ok",
                    start_offset_ms=comp_ms + gr_ms,
                    duration_ms=db_ms,
                    summary=f"返回 {qres.row_count} 行（0 次 LLM）",
                    after_sql=visible(guarded.guarded_sql),
                    attributes_json={"row_count": qres.row_count, "truncated": qres.truncated},
                ),
                QueryTraceStep(
                    query_trace_id=trace.id,
                    span_kind="CHAIN",
                    step_order=4 + len(spans),
                    name="本地规则摘要生成（0 行明细出网）",
                    stage="summary",
                    status="ok",
                    start_offset_ms=comp_ms + gr_ms + db_ms,
                    duration_ms=0,
                    summary=f"chart={chart_spec.chart_type} · llm_call_count=0",
                    attributes_json={"summary_mode": "local_template", "llm_call_count": 0},
                ),
            ]
        )
        for i, span in enumerate(spans, start=4):
            span.query_trace_id = trace.id
            span.step_order = i
            self._repo.session.add(span)
        await self._repo.commit()

        # Project result rows into frontend Track1Row shape
        metric_code = (
            compiled.resolved_metrics[0]
            if compiled.resolved_metrics
            else (spec.metrics[0] if spec.metrics else "value")
        )
        metric_label = (
            compiled.resolved_metric_names[0] if compiled.resolved_metric_names else metric_code
        )
        metric_version = "v1.0"
        for m in bundle.metrics:
            if m.code == metric_code:
                metric_version = m.version
                break

        dim_label = (
            compiled.resolved_dimension_names[0] if compiled.resolved_dimension_names else "维度"
        )
        lower_cols = [c.strip().lower() for c in qres.columns]
        dim_idx: int | None = None
        for d_code in compiled.resolved_dimensions:
            if d_code.strip().lower() in lower_cols:
                dim_idx = lower_cols.index(d_code.strip().lower())
                break
        val_idx: int | None = None
        for m_code in compiled.resolved_metrics:
            if m_code.strip().lower() in lower_cols:
                val_idx = lower_cols.index(m_code.strip().lower())
                break
        if val_idx is None and metric_code.strip().lower() in lower_cols:
            val_idx = lower_cols.index(metric_code.strip().lower())

        def percentage(row: list[Any], suffix: str) -> float | None:
            col = f"{metric_code}_{suffix}".lower()
            if col not in lower_cols:
                return 0.0
            value = row[lower_cols.index(col)]
            return None if value is None else round(_as_float(value) * 100, 2)

        projected_rows: list[RecomputeRowItem] = []
        for r in safe_rows:
            name_val = (
                str(r[dim_idx]) if (dim_idx is not None and dim_idx < len(r)) else metric_label
            )
            num_val = round(
                _as_float(r[val_idx]) if (val_idx is not None and val_idx < len(r)) else 0.0,
                2,
            )
            projected_rows.append(
                RecomputeRowItem(
                    name=name_val,
                    val=num_val,
                    target=0.0,
                    achievePct=0.0,
                    yoy=percentage(r, "yoy"),
                    mom=percentage(r, "mom"),
                    share=percentage(r, "share"),
                )
            )
        total_val = round(sum(item.val for item in projected_rows), 2)
        yoy_values = [item.yoy for item in projected_rows if item.yoy is not None]
        range_label = (
            spec.time_range.relative
            if spec.time_range and spec.time_range.relative
            else f"{compiled.time_bounds[0] or ''} ~ {compiled.time_bounds[1] or ''}".strip(" ~")
            if compiled.time_bounds != (None, None)
            else "全周期"
        )

        return RecomputeResponse(
            metric=metric_code,
            metricLabel=metric_label,
            metricCode=metric_code,
            metricVersion=metric_version,
            rangeLabel=range_label,
            excludeLabel=f"{len(spec.filters)} 个筛选条件" if spec.filters else "默认口径",
            dimLabel=dim_label,
            rows=projected_rows,
            totalVal=total_val,
            totalTarget=0.0,
            totalAchievePct=0.0,
            avgYoy=round(sum(yoy_values) / len(yoy_values), 2) if yoy_values else 0.0,
            trendLabels=[item.name for item in projected_rows[:12]],
            trendValues=[item.val for item in projected_rows[:12]],
            summaryText=summary_text,
            sql=guarded.guarded_sql if include_dev and not private else "",
            durationMs=total_ms,
            traceId=str(trace.id),
            query_trace_id=str(trace.id),
            llm_call_count=0,
            is_recompute=True,
            columns=qres.columns,
            column_types=qres.column_types,
            raw_rows=safe_rows,
            row_count=qres.row_count,
            truncated=qres.truncated,
            spec=spec if not private and (dataset_id is None or include_dev) else None,
            chart_spec=chart_spec,
        )

    # ------------------------------------------------------------------
    # Feedback & Result Export
    # ------------------------------------------------------------------
    async def submit_feedback(
        self,
        message_id: uuid.UUID,
        payload: ChatFeedbackRequest,
        user_ctx: UserSecurityContext,
    ) -> UserFeedback:
        tenant_id = user_ctx.effective_tenant_id
        msg = await self.get_owned_message(message_id, user_ctx)
        if payload.query_trace_id is not None:
            trace = (
                await self._repo.session.execute(
                    select(QueryTrace).where(
                        QueryTrace.id == payload.query_trace_id,
                        QueryTrace.tenant_id == tenant_id,
                    )
                )
            ).scalar_one_or_none()
            if trace is None:
                raise NotFoundError("Query trace not found", code="TRACE_NOT_FOUND")
            if not user_ctx.permits("governance:manage") and trace.user_id != user_ctx.user_id:
                raise NotFoundError("Query trace not found", code="TRACE_NOT_FOUND")
            if msg.query_trace_id is not None and msg.query_trace_id != payload.query_trace_id:
                raise NotFoundError("Query trace not found", code="TRACE_NOT_FOUND")
        existing = await self._repo.get_feedback_by_user_message(
            user_id=user_ctx.user_id, message_id=msg.id
        )
        if existing is not None:
            existing.rating = payload.rating
            existing.reason_code = payload.reason_code
            existing.comment = payload.comment
            existing.corrected_sql = payload.corrected_sql
            if payload.query_trace_id is not None:
                existing.query_trace_id = payload.query_trace_id
            await self._repo.commit()
            await self._repo.refresh(existing)
            return existing

        fb = await self._repo.create_feedback(
            tenant_id=user_ctx.effective_tenant_id,
            user_id=user_ctx.user_id,
            chat_message_id=msg.id,
            query_trace_id=payload.query_trace_id or msg.query_trace_id,
            rating=payload.rating,
            reason_code=payload.reason_code,
            comment=payload.comment,
            corrected_sql=payload.corrected_sql,
        )
        await self._repo.commit()
        await self._repo.refresh(fb)
        return fb

    async def _audit_export(
        self,
        user_ctx: UserSecurityContext,
        message_id: uuid.UUID,
        *,
        output_format: str,
        row_count: int = 0,
        error_code: str | None = None,
    ) -> None:
        outcome = (
            "success"
            if not error_code
            else (
                "denied"
                if error_code in ("OPERATION_FORBIDDEN", "STALE_RESULT", "FORBIDDEN")
                else "error"
            )
        )
        trace = QueryTrace(
            tenant_id=user_ctx.effective_tenant_id,
            request_id=uuid.uuid4().hex,
            user_id=user_ctx.user_id,
            access_stamp=user_ctx.stamp,
            question="问数历史导出",
            caliber_badge="导出",
            track="export",
            guard_status=(
                "blocked" if outcome == "denied" else ("error" if outcome == "error" else "passed")
            ),
            execution_status=outcome,
            row_count=row_count,
            duration_ms=0,
            error_code=error_code,
        )
        self._repo.session.add(trace)
        await self._repo.session.flush()
        self._repo.session.add(
            QueryTraceStep(
                query_trace_id=trace.id,
                step_order=1,
                span_kind="CHAIN",
                name="问数历史导出",
                stage="export",
                status="ok" if outcome == "success" else outcome,
                attributes_json={
                    "message_id": str(message_id),
                    "format": output_format,
                    "row_count": row_count,
                    "outcome": outcome,
                },
            )
        )
        await self._repo.commit()

    async def export_message_result(
        self,
        message_id: uuid.UUID,
        user_ctx: UserSecurityContext,
        *,
        output_format: str = "csv",
    ) -> tuple[str, str, str]:
        """Export stored message query results as formula-safe CSV or JSON (audited)."""
        try:
            msg = await self.get_owned_message(message_id, user_ctx)
            user_ctx.require("results:export")
            meta = msg.metadata_json or {}
            if msg.role != "assistant" or meta.get("access_stamp") != user_ctx.stamp:
                raise ForbiddenError("历史权限已变化，请重新问数", code="STALE_RESULT")
            try:
                dataset_id = uuid.UUID(str(meta.get("dataset_id", "")))
            except (ValueError, TypeError, AttributeError):
                dataset_id = None
            dataset_scope = (user_ctx.scopes or {}).get(dataset_id) if dataset_id else None
            if not user_ctx.is_tenant_admin and not (dataset_scope or {}).get("can_export", False):
                raise ForbiddenError("未授予此数据集的导出权限", code="OPERATION_FORBIDDEN")
            columns: list[str] = list(meta.get("columns") or [])
            rows: list[list[Any]] = list(meta.get("rows") or [])
            if not columns:
                raise BadRequestError(
                    "This chat message contains no tabular query result to export",
                    code="NO_EXPORTABLE_RESULT",
                )
        except (ForbiddenError, BadRequestError, NotFoundError) as exc:
            await self._audit_export(
                user_ctx,
                message_id,
                output_format=output_format,
                error_code=exc.code,
            )
            raise
        except Exception as exc:
            await self._audit_export(
                user_ctx,
                message_id,
                output_format=output_format,
                error_code=type(exc).__name__,
            )
            raise

        meta_truncated = bool(meta.get("truncated", False))
        expected_row_count = meta.get("row_count")
        if isinstance(expected_row_count, int) and expected_row_count > len(rows):
            meta_truncated = True

        try:
            if output_format == "json":
                records = [dict(zip(columns, r, strict=False)) for r in rows]
                content = json.dumps(
                    {
                        "message_id": str(msg.id),
                        "columns": columns,
                        "row_count": len(records),
                        "truncated": meta_truncated,
                        "rows": records,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                media_type = "application/json"
                filename = f"chatbi-export-{msg.id}.json"
            else:
                buf = io.StringIO()
                writer = csv.writer(buf)
                writer.writerow([_safe_csv_cell(c) for c in columns])
                for row in rows:
                    writer.writerow([_safe_csv_cell(v) for v in row])
                content = "\ufeff" + buf.getvalue()
                media_type = "text/csv; charset=utf-8"
                filename = f"chatbi-export-{msg.id}.csv"
        except Exception as exc:
            await self._audit_export(
                user_ctx,
                message_id,
                output_format=output_format,
                error_code=type(exc).__name__,
            )
            raise

        await self._audit_export(
            user_ctx,
            message_id,
            output_format=output_format,
            row_count=len(rows),
        )
        return content, media_type, filename
