"""MySQL 8.0 read-only DataSourceConnector (optional aiomysql driver)."""

from __future__ import annotations

import asyncio
import importlib
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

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

# Write / DDL / administrative privileges that disqualify a MySQL account from being read-only
_MYSQL_WRITE_PRIV_RE = re.compile(
    r"(?i)\b(ALL\s+PRIVILEGES|INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|TRUNCATE|"
    r"REPLACE|INDEX|REFERENCES|SUPER|FILE|LOCK\s+TABLES|EXECUTE|TRIGGER|EVENT|"
    r"CREATE\s+USER|RELOAD|SHUTDOWN|PROCESS|WITH\s+GRANT\s+OPTION)\b"
)


def is_mysql_grants_read_only(grant_lines: list[str]) -> bool:
    """Inspect MySQL SHOW GRANTS output and return True only if strictly read-only."""
    if not grant_lines:
        return False
    has_select_or_usage = False
    for raw in grant_lines:
        line = str(raw).strip()
        if not line:
            continue
        upper = line.upper()
        if "GRANT " not in upper:
            continue
        priv_part = line.split(" ON ", 1)[0]
        if _MYSQL_WRITE_PRIV_RE.search(priv_part) or "WITH GRANT OPTION" in upper:
            return False
        if "SELECT" in priv_part.upper() or "USAGE" in priv_part.upper():
            has_select_or_usage = True
    return has_select_or_usage


def _default_aiomysql_connect(**kwargs: Any) -> Awaitable[Any]:
    try:
        aiomysql = importlib.import_module("aiomysql")
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "MySQL driver 'aiomysql' is not installed. Install with: uv add aiomysql"
        ) from exc
    return aiomysql.connect(**kwargs)  # type: ignore[no-any-return]


class MySQLConnector(InProcessAsyncJobMixin, DataSourceConnector):
    """Read-only MySQL connector enforcing SESSION TRANSACTION READ ONLY and MAX_EXECUTION_TIME."""

    def __init__(
        self,
        *,
        host: str,
        port: int = 3306,
        database: str,
        username: str,
        password: str,
        datasource_id: str = "mysql",
        connect_fn: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.database = database
        self.username = username
        self._password = password
        self.datasource_id = datasource_id
        self._connect_fn = connect_fn or _default_aiomysql_connect

    @property
    def dialect(self) -> str:
        return "mysql"

    async def _open(self, *, timeout_seconds: int = 15) -> Any:
        return await self._connect_fn(
            host=self.host,
            port=self.port,
            db=self.database,
            user=self.username,
            password=self._password,
            connect_timeout=max(3, min(timeout_seconds, 30)),
            autocommit=True,
        )

    async def _apply_session_guards(self, cursor: Any, *, timeout_seconds: int) -> None:
        await cursor.execute("SET SESSION TRANSACTION READ ONLY")
        ms = max(1, timeout_seconds) * 1000
        await cursor.execute(f"SET SESSION MAX_EXECUTION_TIME = {ms}")

    def _verify_grants(self, grant_lines: list[str]) -> bool:
        return is_mysql_grants_read_only(grant_lines)

    async def test_connection(self) -> ConnectionTestResult:
        t0 = time.perf_counter()
        conn = None
        try:
            conn = await self._open(timeout_seconds=10)
            async with conn.cursor() as cur:
                await self._apply_session_guards(cur, timeout_seconds=10)
                await cur.execute("SELECT VERSION()")
                ver_row = await cur.fetchone()
                version = str(ver_row[0]) if ver_row else None
                await cur.execute("SHOW GRANTS FOR CURRENT_USER()")
                rows = await cur.fetchall()
                grant_lines = [str(r[0]) for r in rows if r]
                is_ro = self._verify_grants(grant_lines)
            return ConnectionTestResult(
                ok=True,
                latency_ms=elapsed_ms(t0),
                server_version=version,
                is_read_only_verified=is_ro,
                error_message=None if is_ro else "Account holds write/DDL/admin privileges",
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

    async def list_tables(self, schema: str | None = None) -> list[TableMeta]:
        target_schema = schema or self.database
        conn = await self._open(timeout_seconds=15)
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE, TABLE_ROWS, TABLE_COMMENT
                    FROM information_schema.TABLES
                    WHERE TABLE_SCHEMA = %s
                    ORDER BY TABLE_NAME
                    """,
                    (target_schema,),
                )
                table_rows = await cur.fetchall()

                await cur.execute(
                    """
                    SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE,
                           IS_NULLABLE, COLUMN_KEY, COLUMN_COMMENT
                    FROM information_schema.COLUMNS
                    WHERE TABLE_SCHEMA = %s
                    ORDER BY TABLE_NAME, ORDINAL_POSITION
                    """,
                    (target_schema,),
                )
                col_rows = await cur.fetchall()

            cols_by_key: dict[tuple[str, str], list[ColumnMeta]] = {}
            for r in col_rows:
                key = (str(r[0]), str(r[1]))
                cols_by_key.setdefault(key, []).append(
                    ColumnMeta(
                        name=str(r[2]),
                        data_type=str(r[3]),
                        nullable=str(r[4]).upper() == "YES",
                        is_primary_key=str(r[5]).upper() == "PRI",
                        comment=str(r[6]) if r[6] else None,
                    )
                )

            tables: list[TableMeta] = []
            for r in table_rows:
                s_name, t_name = str(r[0]), str(r[1])
                raw_type = str(r[2]).upper()
                t_type = "view" if "VIEW" in raw_type else "table"
                tables.append(
                    TableMeta(
                        schema_name=s_name,
                        table_name=t_name,
                        table_type=t_type,
                        row_estimate=int(r[3]) if r[3] is not None else None,
                        comment=str(r[4]) if r[4] else None,
                        columns=cols_by_key.get((s_name, t_name), []),
                    )
                )
            return tables
        finally:
            conn.close()

    async def explain_query(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
    ) -> ExplainEstimate:
        _ = params
        conn = await self._open(timeout_seconds=15)
        try:
            async with conn.cursor() as cur:
                await cur.execute(f"EXPLAIN {sql}")
                rows = await cur.fetchall()
                summary = " | ".join(str(r) for r in rows[:5])[:1000]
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
        t0 = time.perf_counter()
        conn = await self._open(timeout_seconds=bounded_timeout)
        try:
            async with asyncio.timeout(bounded_timeout), conn.cursor() as cur:
                await self._apply_session_guards(cur, timeout_seconds=bounded_timeout)
                await cur.execute(sql)
                desc = cur.description or ()
                columns = [str(d[0]) for d in desc]
                col_types = [str(d[1]) for d in desc]
                raw_rows = await cur.fetchmany(bounded_rows + 1)
                truncated = len(raw_rows) > bounded_rows
                sliced = raw_rows[:bounded_rows]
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
            conn.close()
