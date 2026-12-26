"""Pydantic schemas for /api/v1/audit/traces (aligned with BackendAuditTraceDetail)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class TraceStepMessageSchema(BaseModel):
    role: Literal["SYSTEM", "USER", "ASSISTANT"]
    content: str


class AuditTraceStepSchema(BaseModel):
    id: str
    step_id: str
    parent_step_id: str | None = None
    span_kind: str
    step_type: str
    name: str
    stage: str
    status: str
    started_at: datetime | None = None
    start_offset_ms: int = 0
    duration_ms: int = 0
    model_name: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    ttft_ms: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_usd: float | None = None
    dlp_masks: list[str] = Field(default_factory=list)
    redaction_count: int = 0
    summary: str = ""
    messages: list[TraceStepMessageSchema] | None = None
    input_payload: Any | None = None
    output_payload: Any | None = None
    output_format: str | None = None
    before_sql: str | None = None
    after_sql: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class EgressAuditSummarySchema(BaseModel):
    id: str
    provider: str
    model_name: str
    dlp_level: str
    allowed: bool
    redaction_count: int = 0
    matched_rules: list[str] = Field(default_factory=list)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int | None = None
    block_reason: str | None = None


class RepairHistoryItemSchema(BaseModel):
    attempt: int
    stage: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    before_sql: str | None = None
    after_sql: str | None = None
    succeeded: bool = False


class AuditTraceHeaderSchema(BaseModel):
    id: str
    request_id: str
    user_id: str
    user_name: str
    question: str
    track: str
    caliber_badge: str | None = None
    spec_json: dict[str, Any] | None = None
    generated_sql: str | None = None
    guarded_sql: str | None = None
    dialect: str | None = None
    guard_status: str
    guard_notes_json: list[str] = Field(default_factory=list)
    execution_status: str
    row_count: int | None = None
    duration_ms: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    llm_call_count: int = 0
    is_recompute: bool = False
    created_at: datetime


class AuditTraceDetailResponse(BaseModel):
    trace: AuditTraceHeaderSchema
    steps: list[AuditTraceStepSchema] = Field(default_factory=list)
    repair_history: list[RepairHistoryItemSchema] = Field(default_factory=list)
    egress_audits_summary: list[EgressAuditSummarySchema] = Field(default_factory=list)


class AuditTraceListResponse(BaseModel):
    items: list[AuditTraceDetailResponse]
    total: int
