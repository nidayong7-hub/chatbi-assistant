"""Unit tests for SemanticQuerySpec, SSE event schemas, and protocol contracts."""

from __future__ import annotations

import json
import uuid
from datetime import date

import pytest
from app.modules.datasources.connectors.base import DataSourceConnector
from app.modules.llm_gateway.contracts import EgressBlockedError, EgressDLP
from app.modules.nl2sql.contracts import (
    AsyncJobEvent,
    ChatSSEEvent,
    ClarificationEvent,
    ClarificationOption,
    DoneEvent,
    ErrorEvent,
    InterpretationEvent,
    ResultEvent,
    SemanticQuerySpec,
    StageEvent,
    SummaryEvent,
    format_sse_event,
)
from app.modules.query_guard.contracts import QueryGuardrail, UserSecurityContext
from pydantic import TypeAdapter, ValidationError


def test_semantic_query_spec_valid() -> None:
    spec = SemanticQuerySpec(
        dataset="sales.orders_daily",
        metrics=["gmv", "order_count"],
        dimensions=["region", "dt"],
        filters=[
            {"field": "region", "op": "in", "value": ["east", "south"]},
            {"field": "deleted_at", "op": "is_null"},
            {"field": "amount", "op": "between", "value": [100, 5000]},
        ],
        time_range={
            "column": "dt",
            "start": date(2026, 1, 1),
            "end": date(2026, 1, 31),
            "granularity": "day",
        },
        order_by=[{"field": "gmv", "direction": "desc"}],
        limit=50,
    )
    assert spec.dataset == "sales.orders_daily"
    assert spec.limit == 50


@pytest.mark.parametrize(
    "payload",
    [
        # Neither metric nor dimension
        {"dataset": "sales.orders"},
        # SQL injection attempt in dataset / metric / filter
        {"dataset": "sales.orders; DROP TABLE users", "metrics": ["gmv"]},
        {"dataset": "sales.orders", "metrics": ["sum(amount)"]},
        {
            "dataset": "sales.orders",
            "metrics": ["gmv"],
            "filters": [{"field": "a=1--", "op": "eq", "value": 1}],
        },
        # Extra unexpected field forbidden
        {"dataset": "sales.orders", "metrics": ["gmv"], "raw_sql": "SELECT 1"},
        # Invalid filter shapes
        {
            "dataset": "sales.orders",
            "metrics": ["gmv"],
            "filters": [{"field": "r", "op": "in", "value": []}],
        },
        {
            "dataset": "sales.orders",
            "metrics": ["gmv"],
            "filters": [{"field": "r", "op": "between", "value": [1]}],
        },
        {
            "dataset": "sales.orders",
            "metrics": ["gmv"],
            "filters": [{"field": "r", "op": "is_null", "value": "x"}],
        },
        {
            "dataset": "sales.orders",
            "metrics": ["gmv"],
            "filters": [{"field": "r", "op": "eq", "value": None}],
        },
        # Reversed time range
        {
            "dataset": "sales.orders",
            "metrics": ["gmv"],
            "time_range": {"column": "dt", "start": "2026-02-01", "end": "2026-01-01"},
        },
        # Out-of-bounds limit
        {"dataset": "sales.orders", "metrics": ["gmv"], "limit": 0},
        {"dataset": "sales.orders", "metrics": ["gmv"], "limit": 50000},
    ],
)
def test_semantic_query_spec_invalid_rejected(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SemanticQuerySpec.model_validate(payload)


def test_sse_events_roundtrip_and_formatting() -> None:
    adapter: TypeAdapter[ChatSSEEvent] = TypeAdapter(ChatSSEEvent)
    events: list[ChatSSEEvent] = [
        StageEvent(stage="planning", message="正在解析业务口径"),
        ClarificationEvent(
            question="请问您想查看哪个时间范围的 GMV？",
            options=[ClarificationOption(label="近7天", value="last_7d")],
        ),
        InterpretationEvent(
            track="track1_spec",
            explanation="按大区统计 GMV",
            sql_preview="SELECT region, SUM(gmv) FROM orders GROUP BY region LIMIT 100",
            spec=SemanticQuerySpec(dataset="orders", metrics=["gmv"], dimensions=["region"]),
        ),
        ResultEvent(
            columns=["region", "gmv"],
            column_types=["text", "numeric"],
            rows=[["east", 12000]],
            row_count=1,
            truncated=False,
            duration_ms=42,
            chart_hint="bar",
        ),
        AsyncJobEvent(job_id="job-123", status="queued", poll_after_ms=2000),
        SummaryEvent(content="华东大区 GMV 最高", dlp_level="L2"),
        ErrorEvent(code="QUERY_BLOCKED", detail="Forbidden DDL", request_id="req-1"),
        DoneEvent(query_trace_id="trace-1", status="completed"),
    ]

    for evt in events:
        wire = format_sse_event(evt)
        assert wire.startswith(f"event: {evt.event}\ndata: ")
        assert wire.endswith("\n\n")
        raw_data = json.loads(wire.split("data: ", 1)[1].strip())
        raw_data["event"] = evt.event
        parsed = adapter.validate_python(raw_data)
        assert parsed.event == evt.event


def test_protocols_and_security_context() -> None:
    assert hasattr(DataSourceConnector, "execute_sync")
    assert hasattr(DataSourceConnector, "submit_async")
    assert hasattr(QueryGuardrail, "validate_and_rewrite")
    assert hasattr(EgressDLP, "sanitize_and_authorize")

    err = EgressBlockedError("raw rows forbidden", dlp_level="L1", matched_rules=["NO_RAW_ROWS"])
    assert err.status_code == 403
    assert err.code == "LLM_EGRESS_BLOCKED"

    ctx = UserSecurityContext(
        user_id=uuid.uuid4(),
        username="analyst",
        email="analyst@example.com",
        roles=["analyst"],
        attributes_json={"region": ["east"]},
    )
    assert ctx.has_role("analyst")
    assert ctx.has_any_role(("admin", "analyst"))
    assert not ctx.has_role("admin")
