"""MySQL 8.0 read-only DataSourceConnector (optional aiomysql driver)."""

from __future__ import annotations

import asyncio
import importlib
import re
import ssl
import time
from collections.abc import Awaitable, Callable
from typing import Any

from app.core.errors import BadRequestError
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

# Strict allowlist for MySQL read-only privileges (fail-closed on any unknown/role grant)
_MYSQL_ALLOWED_PRIV_RE = re.compile(r"(?i)^(?:USAGE|SELECT(?:\s*\([^)]*\))?|SHOW\s+VIEW)$")
_SUPPORTED_MYSQL_SSL_MODES: frozenset[str] = frozenset(
    {"disabled", "required", "verify_ca", "verify_full"}
)


def build_mysql_ssl_context(
    *,
    use_ssl: bool = False,
    ssl_mode: str | None = None,
    ssl_ca: str | None = None,
) -> ssl.SSLContext | None:
    """Build a verified TLS 1.2+ SSLContext for MySQL/StarRocks/Doris or reject invalid modes."""
    mode = ssl_mode.strip().lower() if ssl_mode else ("verify_full" if use_ssl else "disabled")
    if mode not in _SUPPORTED_MYSQL_SSL_MODES:
        raise BadRequestError(
            f"Unsupported TLS ssl_mode '{ssl_mode}'. Allowed: {sorted(_SUPPORTED_MYSQL_SSL_MODES)}",
            code="UNSUPPORTED_TLS_OPTION",
        )
    if mode == "disabled":
        if use_ssl:
            raise BadRequestError(
                "Conflicting TLS options: ssl=true cannot be combined with ssl_mode='disabled'",
                code="UNSUPPORTED_TLS_OPTION",
            )
        return None
    ctx = ssl.create_default_context(cafile=ssl_ca)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = mode == "verify_full"
    return ctx


def is_mysql_grants_read_only(grant_lines: list[str]) -> bool:
    """Inspect MySQL SHOW GRANTS output using a strict SELECT-only allowlist (fail-closed)."""
    if not grant_lines:
        return False
    has_select = False
    for raw in grant_lines:
        line = str(raw).strip()
        if not line:
            continue
        upper = line.upper()
        if not upper.startswith("GRANT "):
            return False
        if " ON " not in upper or "WITH GRANT OPTION" in upper:
            # Role grants (GRANT 'role' TO 'user') or GRANT OPTION cannot be proven read-only
            return False
        priv_part = line[6:].split(" ON ", 1)[0].strip()
        tokens = [tok.strip() for tok in priv_part.split(",") if tok.strip()]
        if not tokens:
            return False
        for tok in tokens:
            if not _MYSQL_ALLOWED_PRIV_RE.match(tok):
                return False
            if tok.upper().startswith("SELECT"):
                has_select = True
    return has_select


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
        ssl_enabled: bool = False,
        ssl_mode: str | None = None,
        ssl_ca: str | None = None,
        datasource_id: str = "mysql",
        connect_fn: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.database = database
        self.username = username
        self._password = password
        self.ssl_context = build_mysql_ssl_context(
            use_ssl=ssl_enabled,
            ssl_mode=ssl_mode,
            ssl_ca=ssl_ca,
        )
        self.datasource_id = datasource_id
        self._connect_fn = connect_fn or _default_aiomysql_connect

    @property
    def dialect(self) -> str:
        return "mysql"

    async def _open(self, *, timeout_seconds: int = 15) -> Any:
        kwargs: dict[str, Any] = {
            "host": self.host,
            "port": self.port,
            "db": self.database,
            "user": self.username,
            "password": self._password,
            "connect_timeout": max(3, min(timeout_seconds, 30)),
            "autocommit": True,
        }
        if self.ssl_context is not None:
            kwargs["ssl"] = self.ssl_context
        return await self._connect_fn(**kwargs)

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

    async def list_tables(
        self,
        schema: str | None = None,
        *,
        include_columns: bool = True,
        table_name: str | None = None,
    ) -> list[TableMeta]:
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

                col_rows = []
                if include_columns:
                    await cur.execute(
                        """
                        SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE,
                               IS_NULLABLE, COLUMN_KEY, COLUMN_COMMENT
                        FROM information_schema.COLUMNS
                        WHERE TABLE_SCHEMA = %s AND (%s IS NULL OR TABLE_NAME = %s)
                        ORDER BY TABLE_NAME, ORDINAL_POSITION
                        """,
                        (target_schema, table_name, table_name),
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
        conn = await self._open(timeout_seconds=15)
        try:
            async with conn.cursor() as cur:
                if params:
                    await cur.execute(f"EXPLAIN {sql}", params)
                else:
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
        bounded_timeout = max(1, min(timeout_seconds, 120))
        bounded_rows = max(1, min(max_rows, 100_000))
        t0 = time.perf_counter()
        conn = await self._open(timeout_seconds=bounded_timeout)
        try:
            async with asyncio.timeout(bounded_timeout), conn.cursor() as cur:
                await self._apply_session_guards(cur, timeout_seconds=bounded_timeout)
                if params:
                    await cur.execute(sql, params)
                else:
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
