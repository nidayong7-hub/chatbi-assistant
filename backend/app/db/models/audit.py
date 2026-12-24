"""ORM models for query execution traces and LLM egress DLP audits."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import BigInteger, Boolean, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, TimestampMixin, UUIDPrimaryKeyMixin


class QueryTrace(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "query_traces"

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
    # "track1_spec" | "track2_sql" | "file_sandbox"
    track: Mapped[str] = mapped_column(String(32), nullable=False, default="track1_spec")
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
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class LLMEgressAudit(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Immutable audit log for every outbound call through the LLM Egress Gateway."""

    __tablename__ = "llm_egress_audits"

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
