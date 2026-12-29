"""ORM models for query execution traces and LLM egress DLP audits."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import BigInteger, Boolean, Float, ForeignKey, Index, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.models.tenant import DEFAULT_TENANT_ID


class QueryTrace(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "query_traces"
    __table_args__ = (
        Index("ix_query_traces_tenant_created", "tenant_id", "created_at"),
        Index("ix_query_traces_tenant_user", "tenant_id", "user_id"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    access_stamp: Mapped[str | None] = mapped_column(String(64), nullable=True)

    request_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("chat_sessions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    dataset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasets.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    datasource_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasources.id", ondelete="SET NULL"),
        nullable=True,
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    # "track1_spec" | "track2_sql" | "file_sandbox" | "explorer_preview"
    track: Mapped[str] = mapped_column(String(32), nullable=False, default="track1_spec")
    caliber_badge: Mapped[str | None] = mapped_column(String(32), nullable=True)
    spec_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    generated_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    guarded_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    dialect: Mapped[str | None] = mapped_column(String(32), nullable=True)
    guard_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    guard_notes_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    execution_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", index=True
    )
    row_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    llm_call_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_recompute: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class QueryTraceStep(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Fine-grained hierarchical span/step inside a QueryTrace (Langfuse-compatible)."""

    __tablename__ = "query_trace_steps"

    query_trace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_traces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    parent_step_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_trace_steps.id", ondelete="SET NULL"),
        nullable=True,
    )
    # "LLM" | "RETRIEVER" | "GUARDRAIL" | "DB" | "CHAIN"
    span_kind: Mapped[str] = mapped_column(String(24), nullable=False, default="CHAIN")
    step_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    stage: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # "ok" | "repair" | "blocked" | "error"
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ok")
    start_offset_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    model_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ttft_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    dlp_masks_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    redaction_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    messages_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONType, nullable=True)
    input_payload_json: Mapped[Any | None] = mapped_column(JSONType, nullable=True)
    output_payload_json: Mapped[Any | None] = mapped_column(JSONType, nullable=True)
    output_format: Mapped[str | None] = mapped_column(String(32), nullable=True)
    before_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    attributes_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)


class LLMEgressAudit(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Immutable audit log for every outbound call through the LLM Egress Gateway."""

    __tablename__ = "llm_egress_audits"
    __table_args__ = (Index("ix_llm_egress_audits_tenant_created", "tenant_id", "created_at"),)

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    query_trace_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_traces.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    dlp_level: Mapped[str] = mapped_column(String(8), nullable=False, default="L1")
    allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    matched_rules_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    redaction_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    block_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
