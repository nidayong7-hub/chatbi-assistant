"""File-hosted isolated DuckDB read-only DataSourceConnector."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import duckdb

from app.modules.datasources.connectors._async import (
    InProcessAsyncJobMixin,
    elapsed_ms,
    safe_conn_error,
    to_json_safe,
)
from app.modules.datasources.connectors.base import (
    ColumnMeta,
    ConnectionTestResult,
    DataSourceConnector,
    ExplainEstimate,
    QueryResult,
    TableMeta,
)


class DuckDBConnector(InProcessAsyncJobMixin, DataSourceConnector):
    """Isolated read-only DuckDB file connector with external access locked down."""

    def __init__(
        self,
        *,
        db_path: str | Path,
        default_schema: str | None = None,
        datasource_id: str = "duckdb",
    ) -> None:
        self.db_path = Path(db_path)
        self.default_schema = default_schema
        self.datasource_id = datasource_id

    @property
    def dialect(self) -> str:
        return "duckdb"

    def _open_locked_ro(self) -> duckdb.DuckDBPyConnection:
        if not self.db_path.exists():
            raise FileNotFoundError(f"DuckDB sandbox file not found: {self.db_path.name}")
        conn = duckdb.connect(str(self.db_path), read_only=True)
        # Harden sandbox: disallow reading host files or network resources from SQL
        conn.execute("SET enable_external_access = false")
        conn.execute("SET lock_configuration = true")
        return conn

    def _test_sync(self) -> ConnectionTestResult:
        t0 = time.perf_counter()
        conn = None
        try:
            conn = self._open_locked_ro()
            row = conn.execute("SELECT version()").fetchone()
            version = str(row[0]) if row else duckdb.__version__
            return ConnectionTestResult(
                ok=True,
                latency_ms=elapsed_ms(t0),
                server_version=f"DuckDB {version}",
                is_read_only_verified=True,
            )
        except Exception as exc:
            return ConnectionTestResult(
                ok=False,
                latency_ms=elapsed_ms(t0),
                is_read_only_verified=False,
                error_message=safe_conn_error(exc),
            )
        finally:
            if conn is not None:
                conn.close()

    async def test_connection(self) -> ConnectionTestResult:
        return await asyncio.to_thread(self._test_sync)

    def _list_tables_sync(self, schema: str | None) -> list[TableMeta]:
        conn = self._open_locked_ro()
        try:
            target_schema = schema or self.default_schema
            if target_schema:
                t_rows = conn.execute(
                    """
                    SELECT table_schema, table_name, table_type
                    FROM information_schema.tables
                    WHERE table_schema = ?
                    ORDER BY table_schema, table_name
                    """,
                    [target_schema],
                ).fetchall()
            else:
                t_rows = conn.execute(
                    """
                    SELECT table_schema, table_name, table_type
                    FROM information_schema.tables
                    WHERE table_schema NOT IN ('information_schema', 'pg_catalog')
                    ORDER BY table_schema, table_name
                    """
                ).fetchall()

            c_rows = conn.execute(
                """
                SELECT table_schema, table_name, column_name, data_type, is_nullable
                FROM information_schema.columns
                WHERE table_schema NOT IN ('information_schema', 'pg_catalog')
                ORDER BY table_schema, table_name, ordinal_position
                """
            ).fetchall()

            cols_by_key: dict[tuple[str, str], list[ColumnMeta]] = {}
            for r in c_rows:
                key = (str(r[0]), str(r[1]))
                cols_by_key.setdefault(key, []).append(
                    ColumnMeta(
                        name=str(r[2]),
                        data_type=str(r[3]),
                        nullable=str(r[4]).upper() == "YES",
                    )
                )

            tables: list[TableMeta] = []
            for r in t_rows:
                s_name, t_name, raw_type = str(r[0]), str(r[1]), str(r[2]).upper()
                t_type = "view" if "VIEW" in raw_type else "table"
                qs = s_name.replace('"', '""')
                qt = t_name.replace('"', '""')
                quoted = f'"{qs}"."{qt}"'
                row_est: int | None = None
                try:
                    cnt = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()  # noqa: S608
                    row_est = int(cnt[0]) if cnt else None
                except Exception:
                    row_est = None
                tables.append(
                    TableMeta(
                        schema_name=s_name,
                        table_name=t_name,
                        table_type=t_type,
                        row_estimate=row_est,
                        columns=cols_by_key.get((s_name, t_name), []),
                    )
                )
            return tables
        finally:
            conn.close()

    async def list_tables(self, schema: str | None = None) -> list[TableMeta]:
        return await asyncio.to_thread(self._list_tables_sync, schema)

    def _explain_sync(self, sql: str) -> ExplainEstimate:
        conn = self._open_locked_ro()
        try:
            rows = conn.execute(f"EXPLAIN {sql}").fetchall()
            summary = "\n".join(str(r[1]) if len(r) > 1 else str(r[0]) for r in rows[:5])[:1000]
            return ExplainEstimate(
                supported=True,
                raw_plan_summary=summary,
                recommend_async=False,
            )
        except Exception as exc:
            return ExplainEstimate(
                supported=False,
                raw_plan_summary=safe_conn_error(exc),
                recommend_async=False,
            )
        finally:
            conn.close()

    async def explain_query(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
    ) -> ExplainEstimate:
        _ = params
        return await asyncio.to_thread(self._explain_sync, sql)

    def _execute_sync(
        self,
        sql: str,
        timeout_seconds: int,
        max_rows: int,
    ) -> QueryResult:
        t0 = time.perf_counter()
        conn = self._open_locked_ro()
        timer = threading.Timer(float(timeout_seconds), conn.interrupt)
        timer.start()
        try:
            cursor = conn.execute(sql)
            desc = cursor.description or []
            columns = [str(d[0]) for d in desc]
            col_types = [str(d[1]) for d in desc]
            raw_rows = cursor.fetchmany(max_rows + 1)
            truncated = len(raw_rows) > max_rows
            sliced = raw_rows[:max_rows]
            rows = [[to_json_safe(v) for v in r] for r in sliced]
            return QueryResult(
                columns=columns,
                column_types=col_types,
                rows=rows,
                row_count=len(rows),
                truncated=truncated,
                duration_ms=elapsed_ms(t0),
            )
        finally:
            timer.cancel()
            conn.close()

    async def execute_sync(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_seconds: int = 30,
        max_rows: int = 1000,
    ) -> QueryResult:
        _ = params
        bounded_timeout = max(1, min(timeout_seconds, 120))
        bounded_rows = max(1, min(max_rows, 100_000))
        return await asyncio.to_thread(self._execute_sync, sql, bounded_timeout, bounded_rows)
