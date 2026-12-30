"""Unified DataSourceConnector SPI supporting sync and async execution modes."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

JobState = Literal["queued", "running", "succeeded", "failed", "cancelled", "timed_out"]


class ConnectionTestResult(BaseModel):
    """Result of probing connectivity and read-only health on a datasource."""

    ok: bool
    latency_ms: int = Field(ge=0)
    server_version: str | None = None
    is_read_only_verified: bool | None = None
    error_message: str | None = None


class ColumnMeta(BaseModel):
    """Column metadata returned by schema introspection."""

    name: str
    data_type: str
    nullable: bool = True
    is_primary_key: bool = False
    is_partition_key: bool = False
    comment: str | None = None


class TableMeta(BaseModel):
    """Table/view metadata returned by schema introspection."""

    schema_name: str | None = None
    table_name: str
    table_type: Literal["table", "view", "materialized_view"] = "table"
    row_estimate: int | None = None
    comment: str | None = None
    columns: list[ColumnMeta] = Field(default_factory=list)

    ambiguous_bare_name: bool = False
    ambiguous_qualified_name: bool = False


def mark_ambiguous_names(
    tables: list[TableMeta], identities: Iterable[tuple[str | None, str]]
) -> None:
    """Track collisions even when a connector only returns metadata for its default schema."""
    bare: Counter[str] = Counter()
    qualified: Counter[tuple[str, str]] = Counter()
    for schema, name in set(identities):
        bare[name.casefold()] += 1
        qualified[((schema or "").casefold(), name.casefold())] += 1
    for table in tables:
        name = table.table_name.casefold()
        table.ambiguous_bare_name |= bare[name] > 1
        table.ambiguous_qualified_name |= (
            qualified[((table.schema_name or "").casefold(), name)] > 1
        )


class ExplainEstimate(BaseModel):
    """Best-effort query cost and scan estimate from EXPLAIN."""

    supported: bool = True
    estimated_rows: int | None = None
    estimated_cost: float | None = None
    estimated_bytes: int | None = None
    raw_plan_summary: str | None = None
    recommend_async: bool = False


class QueryResult(BaseModel):
    """Tabular result returned from sync or completed async query execution."""

    columns: list[str]
    column_types: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = Field(ge=0)
    truncated: bool = False
    duration_ms: int = Field(ge=0)


class AsyncJobHandle(BaseModel):
    """Opaque handle pointing to an asynchronous query execution."""

    job_id: str
    datasource_id: str
    backend_ref: str | None = None
    submitted_at: datetime


class AsyncJobStatus(BaseModel):
    """Current lifecycle status of an asynchronous query job."""

    job_id: str
    state: JobState
    progress: float | None = Field(default=None, ge=0.0, le=1.0)
    row_count: int | None = None
    error_message: str | None = None
    updated_at: datetime


@runtime_checkable
class DataSourceConnector(Protocol):
    """Protocol implemented by all enterprise datasource connectors and DuckDB sandbox."""

    @property
    def dialect(self) -> str:
        """Target SQL dialect name compatible with sqlglot (e.g. postgres, mysql, clickhouse)."""
        ...

    async def test_connection(self) -> ConnectionTestResult:
        """Verify connectivity, credentials, and optionally read-only privileges."""
        ...

    async def list_tables(
        self,
        schema: str | None = None,
        *,
        include_columns: bool = True,
        table_name: str | None = None,
    ) -> list[TableMeta]:
        """Discover tables. Skip columns for catalog reads or load columns for one table."""
        ...

    async def explain_query(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
    ) -> ExplainEstimate:
        """Estimate query execution cost before running heavy scans."""
        ...

    async def execute_sync(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_seconds: int = 30,
        max_rows: int = 1000,
    ) -> QueryResult:
        """Execute a guarded read-only query synchronously within bounded timeout/rows."""
        ...

    async def submit_async(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_seconds: int = 300,
        max_rows: int = 10000,
    ) -> AsyncJobHandle:
        """Submit a long-running guarded read-only query for asynchronous execution."""
        ...

    async def poll_async(self, handle: AsyncJobHandle) -> AsyncJobStatus:
        """Check status of a previously submitted async query."""
        ...

    async def fetch_async_result(
        self,
        handle: AsyncJobHandle,
        *,
        max_rows: int = 10000,
    ) -> QueryResult:
        """Fetch bounded rows once an async query reaches state='succeeded'."""
        ...

    async def cancel_async(self, handle: AsyncJobHandle) -> bool:
        """Attempt best-effort cancellation of an in-flight async query."""
        ...
