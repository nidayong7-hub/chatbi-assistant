"""Shared async job registry mixin and helpers for DataSourceConnector implementations."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.core.logging import redact_text
from app.modules.datasources.connectors.base import (
    AsyncJobHandle,
    AsyncJobStatus,
    JobState,
    QueryResult,
)


def _utc_now() -> datetime:
    return datetime.now(tz=UTC)


def safe_conn_error(exc: Exception) -> str:
    """Return a concise, secret-redacted error label without leaking raw driver messages."""
    err_type = type(exc).__name__
    msg = redact_text(str(exc).strip())
    if not msg:
        return err_type
    # Avoid leaking DSNs, stack traces, or filesystem paths
    if any(tok in msg for tok in ("://", "Traceback", "\n", "/")):
        return f"Database connection error ({err_type})"
    return f"{err_type}: {msg[:160]}"


def to_json_safe(value: Any) -> Any:
    """Convert driver-specific cell values (Decimal, datetime, bytes, UUID) to JSON types."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, bytes):
        return f"<bytes:{len(value)}>"
    if isinstance(value, (list, tuple)):
        return [to_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): to_json_safe(v) for k, v in value.items()}
    # Decimal, date, datetime, UUID, etc.
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    if type(value).__name__ == "Decimal":
        return float(value)
    return str(value)


def elapsed_ms(start_perf: float) -> int:
    return max(0, int((time.perf_counter() - start_perf) * 1000))


@dataclass
class _AsyncJobRecord:
    job_id: str
    datasource_id: str
    state: JobState = "queued"
    result: QueryResult | None = None
    error_message: str | None = None
    updated_at: datetime = field(default_factory=_utc_now)
    task: asyncio.Task[None] | None = None


class InProcessAsyncJobMixin:
    """Provides submit/poll/fetch/cancel SPI backed by bounded asyncio tasks."""

    datasource_id: str = "inline"

    def _job_store(self) -> dict[str, _AsyncJobRecord]:
        store: dict[str, _AsyncJobRecord] | None = getattr(self, "_jobs", None)
        if store is None:
            store = {}
            self._jobs = store
        return store

    async def execute_sync(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_seconds: int = 30,
        max_rows: int = 1000,
    ) -> QueryResult:
        raise NotImplementedError

    async def submit_async(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_seconds: int = 300,
        max_rows: int = 10000,
    ) -> AsyncJobHandle:
        job_id = uuid.uuid4().hex
        now = _utc_now()
        record = _AsyncJobRecord(
            job_id=job_id,
            datasource_id=self.datasource_id,
            state="queued",
            updated_at=now,
        )
        store = self._job_store()
        store[job_id] = record

        async def _runner() -> None:
            record.state = "running"
            record.updated_at = _utc_now()
            try:
                res = await self.execute_sync(
                    sql,
                    params,
                    timeout_seconds=timeout_seconds,
                    max_rows=max_rows,
                )
                record.result = res
                record.state = "succeeded"
            except TimeoutError:
                record.state = "timed_out"
                record.error_message = f"Query exceeded timeout ({timeout_seconds}s)"
            except asyncio.CancelledError:
                record.state = "cancelled"
                record.error_message = "Query was cancelled"
                raise
            except Exception as exc:
                record.state = "failed"
                record.error_message = safe_conn_error(exc)
            finally:
                record.updated_at = _utc_now()

        record.task = asyncio.create_task(_runner())
        return AsyncJobHandle(
            job_id=job_id,
            datasource_id=self.datasource_id,
            backend_ref=job_id,
            submitted_at=now,
        )

    async def poll_async(self, handle: AsyncJobHandle) -> AsyncJobStatus:
        record = self._job_store().get(handle.job_id)
        if record is None:
            return AsyncJobStatus(
                job_id=handle.job_id,
                state="failed",
                error_message="Async job handle not found",
                updated_at=_utc_now(),
            )
        return AsyncJobStatus(
            job_id=record.job_id,
            state=record.state,
            progress=1.0 if record.state == "succeeded" else None,
            row_count=record.result.row_count if record.result else None,
            error_message=record.error_message,
            updated_at=record.updated_at,
        )

    async def fetch_async_result(
        self,
        handle: AsyncJobHandle,
        *,
        max_rows: int = 10000,
    ) -> QueryResult:
        record = self._job_store().get(handle.job_id)
        if record is None:
            raise LookupError(f"Async job {handle.job_id} not found")
        if record.state != "succeeded" or record.result is None:
            raise RuntimeError(f"Async job {handle.job_id} is in state '{record.state}'")
        if len(record.result.rows) > max_rows:
            return record.result.model_copy(
                update={
                    "rows": record.result.rows[:max_rows],
                    "row_count": max_rows,
                    "truncated": True,
                }
            )
        return record.result

    async def cancel_async(self, handle: AsyncJobHandle) -> bool:
        record = self._job_store().get(handle.job_id)
        if record is None or record.task is None:
            return False
        if record.task.done():
            return False
        record.task.cancel()
        record.state = "cancelled"
        record.updated_at = _utc_now()
        return True
