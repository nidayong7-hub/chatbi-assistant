"""RBAC & secret-redaction projections for QueryTrace audit API responses."""

from __future__ import annotations

import re
from typing import Any

from app.core.logging import redact_text, redact_value
from app.db.models.audit import LLMEgressAudit, QueryTrace, QueryTraceStep
from app.modules.audit.schemas import (
    AuditTraceDetailResponse,
    AuditTraceHeaderSchema,
    AuditTraceStepSchema,
    EgressAuditSummarySchema,
    RepairHistoryItemSchema,
    TraceStepMessageSchema,
)
from app.modules.query_guard.contracts import UserSecurityContext

_PHYS_REF_RE = re.compile(
    r'(?<![@/\w])'
    r'(?:"[^"\r\n]+\"\."[^"\r\n]+"|`[^`\r\n]+`\.`[^`\r\n]+`|\[[^\]\r\n]+\]\.\[[^\]\r\n]+\]'
    r'|[\w\u4e00-\u9fff-]+\.[\w\u4e00-\u9fff-]+)'
    r'(?![@\w.])'
)
_SQL_TABLE_CTX_RE = re.compile(
    r'(\b(?:FROM|JOIN|INTO|TABLE|UPDATE)\s+)(?:"[^"\r\n]+"|`[^`\r\n]+`|\[[^\]\r\n]+\]|[\w\u4e00-\u9fff.-]+)',
    re.IGNORECASE,
)
_PREVIEW_HEADER_RE = re.compile(r'(\[数据浏览预览\]\s+)([^\s(]+)')


def _redact_physical_refs(text: str) -> str:
    """Mask schema.table, quoted/CJK/hyphenated identifiers, and bare table names for viewers."""

    def _mask_dotted(match: re.Match[str]) -> str:
        tok = match.group(0)
        # Preserve plain decimals (1.5) and version tags (v2.0)
        if re.fullmatch(r"\d+\.\d+", tok) or re.fullmatch(r"v\d+\.\d+", tok, re.IGNORECASE):
            return tok
        return "[数据表]"

    masked = _PHYS_REF_RE.sub(_mask_dotted, text)
    masked = _SQL_TABLE_CTX_RE.sub(r"\1[数据表]", masked)
    masked = _PREVIEW_HEADER_RE.sub(r"\1[数据表]", masked)
    return masked


_SAFE_SPAN_SUMMARY: dict[str, str] = {
    "LLM": "已完成语义查询规划（未发送明细行数据）。",
    "RETRIEVER": "已完成授权语义口径检索与范围裁剪。",
    "GUARDRAIL": "已完成只读安全校验与权限范围应用。",
    "PYTHON_COMPUTE": "已在隔离环境中完成计算。",
    "DB": "已在只读数据源完成查询并返回结果。",
    "CHAIN": "已完成本地流程处理。",
}

_SAFE_SPAN_TITLE: dict[str, str] = {
    "LLM": "语义规划",
    "RETRIEVER": "口径检索",
    "GUARDRAIL": "安全校验",
    "PYTHON_COMPUTE": "Python 指标计算",
    "DB": "只读查询",
    "CHAIN": "本地处理",
}

_FORBIDDEN_TRACE_KEYS: frozenset[str] = frozenset(
    {
        "embedding",
        "embeddings",
        "query_embedding",
        "vector",
        "raw_vector",
        "vectors",
        "siliconflow_api_key",
        "embedding_api_key",
        "llm_api_key",
        "api_key",
    }
)


def _scrub_trace_payload(value: Any, *, _depth: int = 0) -> Any:
    """Strip raw vectors and credentials even in privileged dev traces."""
    if _depth > 10:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            k_str = str(k)
            if k_str.lower() in _FORBIDDEN_TRACE_KEYS:
                cleaned[k_str] = "[REDACTED]"
            else:
                cleaned[k_str] = _scrub_trace_payload(v, _depth=_depth + 1)
        return cleaned
    if isinstance(value, list):
        return [_scrub_trace_payload(item, _depth=_depth + 1) for item in value]
    if isinstance(value, tuple):
        return [_scrub_trace_payload(item, _depth=_depth + 1) for item in value]
    return value


def can_view_dev_trace(user_ctx: UserSecurityContext) -> bool:
    """Only callers with trace:view_dev + trace:read receive SQL diffs, prompts, and raw errors."""
    return user_ctx.permits("trace:view_dev") and user_ctx.permits("trace:read")


def _safe_business_summary(span_kind: str, status: str) -> str:
    lower = status.lower()
    if "block" in lower or lower in {"denied", "forbidden"}:
        return "请求未通过安全或权限校验，已被拦截。"
    if "err" in lower or lower in {"failed", "timeout"}:
        return "当前步骤执行异常，已按权限脱敏。"
    return _SAFE_SPAN_SUMMARY.get(span_kind.upper(), "已完成当前步骤处理。")


def _project_step(step: QueryTraceStep, *, include_dev: bool) -> AuditTraceStepSchema:
    kind = step.span_kind.upper()
    if not include_dev:
        return AuditTraceStepSchema(
            id=str(step.id),
            step_id=str(step.id),
            parent_step_id=None,
            span_kind=kind,
            step_type=kind,
            name=_SAFE_SPAN_TITLE.get(kind, "执行步骤"),
            stage=step.stage,
            status=step.status,
            started_at=step.created_at,
            start_offset_ms=step.start_offset_ms,
            duration_ms=step.duration_ms,
            redaction_count=step.redaction_count,
            summary=_safe_business_summary(kind, step.status),
            error_code=step.error_code if step.status in ("blocked", "error") else None,
        )

    messages: list[TraceStepMessageSchema] | None = None
    if step.messages_json:
        messages = []
        for m in step.messages_json:
            role_raw = str(m.get("role", "USER")).upper()
            role = role_raw if role_raw in ("SYSTEM", "USER", "ASSISTANT") else "USER"
            messages.append(
                TraceStepMessageSchema(
                    role=role,
                    content=redact_text(str(m.get("content", ""))),
                )
            )

    safe_attrs = _scrub_trace_payload(redact_value(step.attributes_json or {}))
    attrs_dict: dict[str, Any] = safe_attrs if isinstance(safe_attrs, dict) else {}
    is_private_sql = attrs_dict.get("private_sql") is True

    return AuditTraceStepSchema(
        id=str(step.id),
        step_id=str(step.id),
        parent_step_id=str(step.parent_step_id) if step.parent_step_id else None,
        span_kind=kind,
        step_type=kind,
        name=step.name,
        stage=step.stage,
        status=step.status,
        started_at=step.created_at,
        start_offset_ms=step.start_offset_ms,
        duration_ms=step.duration_ms,
        model_name=step.model_name,
        temperature=step.temperature,
        max_tokens=step.max_tokens,
        ttft_ms=step.ttft_ms,
        prompt_tokens=step.prompt_tokens,
        completion_tokens=step.completion_tokens,
        tokens_in=step.prompt_tokens,
        tokens_out=step.completion_tokens,
        cost_usd=step.cost_usd,
        dlp_masks=list(step.dlp_masks_json or []),
        redaction_count=step.redaction_count,
        summary=redact_text(step.summary or ""),
        messages=messages,
        input_payload=_scrub_trace_payload(redact_value(step.input_payload_json))
        if step.input_payload_json is not None
        else None,
        output_payload=_scrub_trace_payload(redact_value(step.output_payload_json))
        if step.output_payload_json is not None
        else None,
        output_format=step.output_format,
        before_sql=(
            "[已隐藏本地筛选条件]"
            if is_private_sql and step.before_sql
            else (redact_text(step.before_sql) if step.before_sql else None)
        ),
        after_sql=(
            "[已隐藏本地筛选条件]"
            if is_private_sql and step.after_sql
            else (redact_text(step.after_sql) if step.after_sql else None)
        ),
        error_code=step.error_code,
        error_message=redact_text(step.error_message) if step.error_message else None,
        attributes=attrs_dict,
    )


def project_trace_detail(
    trace: QueryTrace,
    *,
    user_name: str,
    steps: list[QueryTraceStep],
    egress_audits: list[LLMEgressAudit],
    include_dev: bool,
) -> AuditTraceDetailResponse:
    """Build BackendAuditTraceDetail with fail-closed redaction for non-privileged callers."""
    if include_dev:
        safe_spec = redact_value(trace.spec_json) if trace.spec_json is not None else None
        header = AuditTraceHeaderSchema(
            id=str(trace.id),
            request_id=trace.request_id,
            user_id=str(trace.user_id),
            user_name=user_name,
            question=redact_text(trace.question),
            caliber_badge=trace.caliber_badge,
            track=trace.track,
            spec_json=safe_spec if isinstance(safe_spec, dict) else None,
            generated_sql=redact_text(trace.generated_sql) if trace.generated_sql else None,
            guarded_sql=redact_text(trace.guarded_sql) if trace.guarded_sql else None,
            dialect=trace.dialect,
            guard_status=trace.guard_status,
            guard_notes_json=[redact_text(n) for n in (trace.guard_notes_json or [])],
            execution_status=trace.execution_status,
            row_count=trace.row_count,
            duration_ms=trace.duration_ms,
            error_code=trace.error_code,
            error_message=redact_text(trace.error_message) if trace.error_message else None,
            llm_call_count=trace.llm_call_count,
            is_recompute=trace.is_recompute,
            created_at=trace.created_at,
        )
        repairs: list[RepairHistoryItemSchema] = []
        repair_attempt = 0
        for s in steps:
            attrs = s.attributes_json or {}
            is_repair = (
                s.status == "repair"
                or s.stage.lower() == "repair"
                or (attrs.get("is_repair") is True)
            )
            if not is_repair:
                continue
            repair_attempt += 1
            raw_succeeded = attrs.get("repair_succeeded")
            if isinstance(raw_succeeded, bool):
                succeeded = raw_succeeded
            elif s.status.lower() == "ok":
                succeeded = True
            else:
                # Fail-closed per attempt: never infer success by scanning unrelated steps
                succeeded = False
            repairs.append(
                RepairHistoryItemSchema(
                    attempt=repair_attempt,
                    stage=s.stage or None,
                    error_code=s.error_code,
                    error_message=redact_text(s.error_message) if s.error_message else None,
                    before_sql=redact_text(s.before_sql) if s.before_sql else None,
                    after_sql=redact_text(s.after_sql) if s.after_sql else None,
                    succeeded=succeeded,
                )
            )
        egress = [
            EgressAuditSummarySchema(
                id=str(e.id),
                provider=e.provider,
                model_name=e.model_name,
                dlp_level=e.dlp_level,
                allowed=e.allowed,
                redaction_count=e.redaction_count,
                matched_rules=list(e.matched_rules_json or []),
                prompt_tokens=e.prompt_tokens,
                completion_tokens=e.completion_tokens,
                latency_ms=e.latency_ms,
                block_reason=redact_text(e.block_reason) if e.block_reason else None,
            )
            for e in egress_audits
        ]
    else:
        header = AuditTraceHeaderSchema(
            id=str(trace.id),
            request_id=trace.request_id,
            user_id=str(trace.user_id),
            user_name=user_name,
            question=_redact_physical_refs(redact_text(trace.question)),
            caliber_badge=trace.caliber_badge,
            track=(
                "免 LLM 快速重算"
                if trace.is_recompute
                else "安全拦截"
                if trace.guard_status.lower() == "blocked"
                else trace.track
            ),
            spec_json=None,
            generated_sql=None,
            guarded_sql=None,
            dialect=None,
            guard_status=trace.guard_status,
            guard_notes_json=["已按角色权限过滤"] if trace.guard_notes_json else [],
            execution_status=trace.execution_status,
            row_count=trace.row_count,
            duration_ms=trace.duration_ms,
            error_code=trace.error_code
            if trace.execution_status in ("failed", "blocked")
            else None,
            error_message=None,
            llm_call_count=0 if trace.is_recompute else trace.llm_call_count,
            is_recompute=trace.is_recompute,
            created_at=trace.created_at,
        )
        repairs = []
        egress = []

    return AuditTraceDetailResponse(
        trace=header,
        steps=[_project_step(s, include_dev=include_dev) for s in steps],
        repair_history=repairs,
        egress_audits_summary=egress,
    )
