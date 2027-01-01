"""Track 1 SemanticQuerySpec schema and SSE streaming event contracts."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator, model_validator

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")

FilterOp = Literal[
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "between",
    "like",
    "contains",
    "is_null",
    "is_not_null",
]
TimeGranularity = Literal["hour", "day", "week", "month", "quarter", "year"]
SortDirection = Literal["asc", "desc"]
CaliberBadge = Literal["certified", "metric_backed_exploratory", "unmodeled_sql"]
QueryTrack = Literal["track1_spec", "track2_sql", "file_sandbox"]


def _validate_identifier(value: str, field_name: str) -> str:
    if not _IDENTIFIER_RE.match(value):
        raise ValueError(f"Invalid {field_name} identifier '{value}'")
    return value


class SemanticFilter(BaseModel):
    """Single strongly typed filter predicate referencing a semantic dimension/column."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1, max_length=128)
    op: FilterOp
    value: Any = None

    @field_validator("field")
    @classmethod
    def _check_field(cls, value: str) -> str:
        return _validate_identifier(value, "filter field")

    @model_validator(mode="after")
    def _check_value_shape(self) -> SemanticFilter:
        if self.op in {"is_null", "is_not_null"}:
            if self.value is not None:
                raise ValueError(f"Operator '{self.op}' must not include a value")
        elif self.op in {"in", "not_in"}:
            if not isinstance(self.value, list) or len(self.value) == 0:
                raise ValueError(f"Operator '{self.op}' requires a non-empty list value")
        elif self.op == "between":
            if not isinstance(self.value, list) or len(self.value) != 2:
                raise ValueError("Operator 'between' requires a list of exactly 2 values")
        else:
            if self.value is None:
                raise ValueError(f"Operator '{self.op}' requires a non-null value")
            if isinstance(self.value, (list, dict)):
                raise ValueError(f"Operator '{self.op}' requires a scalar value")
        return self


class TimeRangeSpec(BaseModel):
    """Explicit or relative time range filter applied to a time dimension."""

    model_config = ConfigDict(extra="forbid")

    column: str = Field(min_length=1, max_length=128)
    start: date | datetime | None = None
    end: date | datetime | None = None
    relative: str | None = Field(default=None, max_length=64)
    granularity: TimeGranularity | None = None

    @field_validator("column")
    @classmethod
    def _check_column(cls, value: str) -> str:
        return _validate_identifier(value, "time column")

    @field_validator("relative")
    @classmethod
    def _check_relative(cls, value: str | None) -> str | None:
        if value is not None and not re.match(r"^[a-z0-9_:\- ]+$", value):
            raise ValueError(f"Invalid relative time expression '{value}'")
        return value

    @model_validator(mode="after")
    def _check_bounds(self) -> TimeRangeSpec:
        if self.relative is None and self.start is None and self.end is None:
            raise ValueError("TimeRangeSpec requires 'relative', 'start', or 'end'")
        if self.start is not None and self.end is not None:
            start_key = self.start.date() if isinstance(self.start, datetime) else self.start
            end_key = self.end.date() if isinstance(self.end, datetime) else self.end
            if start_key > end_key:
                raise ValueError("TimeRangeSpec 'start' must be <= 'end'")
        return self


class OrderBySpec(BaseModel):
    """Sort directive referencing a selected metric or dimension."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1, max_length=128)
    direction: SortDirection = "desc"

    @field_validator("field")
    @classmethod
    def _check_field(cls, value: str) -> str:
        return _validate_identifier(value, "order_by field")


class SemanticQuerySpec(BaseModel):
    """Track 1 structured query intent emitted by LLM and compiled deterministically to SQL."""

    model_config = ConfigDict(extra="forbid")

    dataset: str = Field(min_length=1, max_length=128)
    metrics: list[str] = Field(default_factory=list, max_length=20)
    dimensions: list[str] = Field(default_factory=list, max_length=12)
    filters: list[SemanticFilter] = Field(default_factory=list, max_length=30)
    time_range: TimeRangeSpec | None = None
    order_by: list[OrderBySpec] = Field(default_factory=list, max_length=10)
    limit: int = Field(default=100, ge=1, le=10000)
    top_n: int | None = Field(None, ge=1, le=10000)
    comparisons: list[Literal["yoy", "mom"]] = Field(default_factory=list, max_length=2)
    share: bool = False

    @field_validator("dataset")
    @classmethod
    def _check_dataset(cls, value: str) -> str:
        return _validate_identifier(value, "dataset")

    @field_validator("metrics")
    @classmethod
    def _check_metrics(cls, values: list[str]) -> list[str]:
        return [_validate_identifier(v, "metric") for v in values]

    @field_validator("dimensions")
    @classmethod
    def _check_dimensions(cls, values: list[str]) -> list[str]:
        return [_validate_identifier(v, "dimension") for v in values]

    @model_validator(mode="after")
    def _check_non_empty_selection(self) -> SemanticQuerySpec:
        if (self.comparisons or self.share or self.top_n) and not self.metrics:
            raise ValueError("BI calculations require metrics")
        if self.comparisons and (
            len(set(self.comparisons)) != len(self.comparisons)
            or not self.time_range
            or not (self.time_range.relative or (self.time_range.start and self.time_range.end))
        ):
            raise ValueError("Comparisons require unique periods and bounded time_range")
        if not self.metrics and not self.dimensions:
            raise ValueError("SemanticQuerySpec must request at least one metric or dimension")
        return self


class Track2Required(BaseModel):
    needs_track2: Literal[True]
    fallback_reason: str | None = Field(default=None, max_length=256)


class Track1Plan(RootModel[Track2Required | SemanticQuerySpec]):
    """The planning protocol allows refusal without weakening the executable spec."""

    @model_validator(mode="before")
    @classmethod
    def _strip_negative_flag(cls, value: Any) -> Any:
        if isinstance(value, dict) and value.get("needs_track2") is False:
            return {k: v for k, v in value.items() if k not in {"needs_track2", "fallback_reason"}}
        return value


# --- SSE Streaming Event Contracts ---


class StageEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: Literal["stage"] = "stage"
    stage: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=500)


class DimensionBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    term: str = Field(min_length=1, max_length=2000)
    dimension: str = Field(min_length=1, max_length=64)
    canonical_value: str | None = Field(None, max_length=4096)


class Alternative(BaseModel):
    dimension: str
    label: str
    recompute_token: str


class ClarificationOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric_id: str | None = None
    binding: DimensionBinding | None = None
    anchored_table: str | None = None
    datasource_id: str | None = None
    label: str = Field(min_length=1, max_length=120)
    value: str = Field(min_length=1, max_length=200)


class ClarificationEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["dimension", "entity", "unmatched", "general"] = "general"
    event: Literal["clarification"] = "clarification"
    question: str = Field(min_length=1, max_length=500)
    options: list[ClarificationOption] = Field(default_factory=list)


class InterpretationEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    disambiguation_alternatives: list[Alternative] = Field(default_factory=list)
    match_notes: list[str] = Field(default_factory=list)
    event: Literal["interpretation"] = "interpretation"
    caliber_badge: CaliberBadge | None = None
    track: QueryTrack
    explanation: str = Field(min_length=1, max_length=2000)
    sql_preview: str | None = None
    spec: SemanticQuerySpec | None = None


class ChartSpec(BaseModel):
    """Auto-recommended chart configuration derived locally from result shape."""

    model_config = ConfigDict(extra="forbid")

    chart_type: Literal["kpi", "bar", "line", "pie", "table"] = "table"
    x_field: str | None = None
    y_fields: list[str] = Field(default_factory=list)
    reason: str = ""


class StepTraceEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: Literal["step_trace"] = "step_trace"
    step: dict[str, Any]


class ResultEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: Literal["result"] = "result"
    caliber_badge: CaliberBadge | None = None
    columns: list[str]
    column_types: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = Field(ge=0)
    truncated: bool = False
    duration_ms: int = Field(ge=0)
    chart_hint: str | None = None
    chart_spec: ChartSpec | None = None


class AsyncJobEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: Literal["async_job"] = "async_job"
    job_id: str = Field(min_length=1, max_length=128)
    status: Literal["queued", "running", "succeeded", "failed", "cancelled", "timed_out"]
    message: str | None = None
    poll_after_ms: int = Field(default=2000, ge=250, le=30000)


class SummaryEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: Literal["summary"] = "summary"
    content: str = Field(min_length=1)
    dlp_level: Literal["L1", "L2", "L3"] = "L1"


class ErrorEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: Literal["error"] = "error"
    code: str = Field(min_length=1, max_length=64)
    detail: str = Field(min_length=1, max_length=1000)
    request_id: str = Field(min_length=1, max_length=64)


class DoneEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: Literal["done"] = "done"
    query_trace_id: str | None = None
    status: Literal["completed", "clarification_required", "async_submitted", "failed"] = (
        "completed"
    )


ChatSSEEvent = Annotated[
    StageEvent
    | StepTraceEvent
    | ClarificationEvent
    | InterpretationEvent
    | ResultEvent
    | AsyncJobEvent
    | SummaryEvent
    | ErrorEvent
    | DoneEvent,
    Field(discriminator="event"),
]


def format_sse_event(evt: ChatSSEEvent) -> str:
    """Serialize a typed SSE event into wire format (`event: ...\ndata: ...\n\n`)."""
    data = json.dumps(evt.model_dump(mode="json", exclude={"event"}), ensure_ascii=False)
    return f"event: {evt.event}\ndata: {data}\n\n"
