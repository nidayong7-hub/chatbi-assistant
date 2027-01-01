"""Pydantic schemas for /api/v1/chat sessions, messages, SSE ask, 0-LLM recompute, & export."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.nl2sql.contracts import ChartSpec, DimensionBinding, SemanticQuerySpec


class HandoffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    handoff_ref: str = Field(min_length=32, max_length=32)


class CreateChatSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="新对话", min_length=1, max_length=200)
    domain: str | None = Field(default=None, max_length=64)
    domain_id: uuid.UUID | None = None
    dataset_id: uuid.UUID | None = None
    uploaded_file_id: uuid.UUID | None = None


class UpdateChatSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    status: Literal["active", "archived"] | None = None


class ChatSessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    dashboard_locked: bool = False
    prefill: str | None = None
    dataset_name: str | None = None
    domain_code: str | None = None
    domain_name: str | None = None
    block_reason: str | None = None
    id: uuid.UUID
    user_id: uuid.UUID
    domain_id: uuid.UUID | None = None
    dataset_id: uuid.UUID | None = None
    uploaded_file_id: uuid.UUID | None = None
    title: str
    status: str
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ChatMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    session_id: uuid.UUID
    role: str
    content: str
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    query_trace_id: uuid.UUID | None = None
    created_at: datetime | None = None


class DeleteChatSessionResponse(BaseModel):
    ok: bool = True
    id: uuid.UUID


class ChatAskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: uuid.UUID | None = None
    domain: str | None = Field(default=None, max_length=64)
    domain_id: uuid.UUID | None = None
    question: str = Field(min_length=1, max_length=2000)
    datasource_id: uuid.UUID | None = None
    anchored_table: str | None = Field(default=None, max_length=255)
    dataset_ref: str | None = Field(default=None, max_length=255)
    dataset_id: uuid.UUID | None = None
    track: Literal["auto", "track1_spec", "track2_sql"] = "auto"
    clarification_selected: bool = False
    selected_metric_id: uuid.UUID | None = None
    bindings: list[DimensionBinding] = Field(default_factory=list, max_length=30)


class SwitchDimension(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recompute_token: str = Field(min_length=1, max_length=100000)


class RecomputeRowItem(BaseModel):
    name: str
    val: float
    target: float = 0.0
    achievePct: float = 0.0  # noqa: N815
    yoy: float | None = 0.0
    mom: float | None = 0.0
    share: float | None = None


class RecomputeResponse(BaseModel):
    """Frontend-compatible RecomputeResponse + explicit 0-LLM audit metadata."""

    metric: str
    metricLabel: str  # noqa: N815
    metricCode: str  # noqa: N815
    metricVersion: str = "v1.0"  # noqa: N815
    rangeLabel: str = ""  # noqa: N815
    excludeLabel: str = ""  # noqa: N815
    dimLabel: str = ""  # noqa: N815
    rows: list[RecomputeRowItem] = Field(default_factory=list)
    totalVal: float = 0.0  # noqa: N815
    totalTarget: float = 0.0  # noqa: N815
    totalAchievePct: float = 0.0  # noqa: N815
    avgYoy: float = 0.0  # noqa: N815
    trendLabels: list[str] = Field(default_factory=list)  # noqa: N815
    trendValues: list[float] = Field(default_factory=list)  # noqa: N815
    summaryText: str = ""  # noqa: N815
    sql: str = ""
    durationMs: int = 0  # noqa: N815
    traceId: str = ""  # noqa: N815
    # Explicit contract & audit fields for 0-LLM verification
    query_trace_id: str = ""
    llm_call_count: Literal[0] = 0
    is_recompute: Literal[True] = True
    columns: list[str] = Field(default_factory=list)
    column_types: list[str] = Field(default_factory=list)
    raw_rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    spec: SemanticQuerySpec | None = None
    chart_spec: ChartSpec | None = None


class ChatFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rating: Literal[1, -1]
    reason_code: str | None = Field(default=None, max_length=64)
    comment: str | None = Field(default=None, max_length=2000)
    corrected_sql: str | None = Field(default=None, max_length=20000)
    query_trace_id: uuid.UUID | None = None


class ChatFeedbackByBodyRequest(ChatFeedbackRequest):
    chat_message_id: uuid.UUID


class ChatFeedbackResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    chat_message_id: uuid.UUID
    query_trace_id: uuid.UUID | None = None
    rating: int
    reason_code: str | None = None
    comment: str | None = None
    promoted_to_golden: bool = False
    created_at: datetime | None = None
