"""PostgreSQL read-only DataSourceConnector backed by asyncpg."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

import asyncpg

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
    mark_ambiguous_names,
)

_SAFE_SCHEMA_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_NAMED_PARAM_RE = re.compile(
    r"('(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|--[^\n]*|/\*[\s\S]*?\*/)"
    r"|(?::([A-Za-z_][A-Za-z0-9_]*))"
    r"|(?:\$([A-Za-z_][A-Za-z0-9_]*))"
    r"|(?:%\(([A-Za-z_][A-Za-z0-9_]*)\)s)"
)


def bind_pg_named_params(
    sql: str,
    params: dict[str, Any] | None,
) -> tuple[str, list[Any]]:
    """Rewrite :name / $name / %(name)s outside quotes/comments to asyncpg $1, $2 positional."""
    if not params:
        return sql, []

    order_map: dict[str, int] = {}
    args: list[Any] = []

    def _replace(match: re.Match[str]) -> str:
        literal_or_comment = match.group(1)
        if literal_or_comment is not None:
            return literal_or_comment
        name = match.group(2) or match.group(3) or match.group(4)
        if name not in params:
            raise ValueError(f"Missing query parameter: {name!r}")
        if name not in order_map:
            args.append(params[name])
            order_map[name] = len(args)
        return f"${order_map[name]}"

    rewritten = _NAMED_PARAM_RE.sub(_replace, sql)
    return rewritten, args


# Checks if the current session role is superuser or holds write/DDL privileges
# at role, database, schema, table, or column level. Returns 0 rows when strictly read-only.
_WRITE_PRIVILEGE_PROBE_SQL = """
SELECT 'is_superuser_or_writer_role' AS reason
FROM pg_roles
WHERE rolname = current_user
  AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls)
UNION ALL
SELECT 'db_create_priv' AS reason
WHERE has_database_privilege(current_user, current_database(), 'CREATE')
UNION ALL
SELECT 'schema_create_priv' AS reason
FROM information_schema.schemata
WHERE schema_name NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
  AND has_schema_privilege(current_user, schema_name, 'CREATE')
UNION ALL
SELECT 'table_write_priv' AS reason
FROM information_schema.tables
WHERE table_schema NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
  AND (
    has_table_privilege(
      current_user, quote_ident(table_schema) || '.' || quote_ident(table_name), 'INSERT'
    )
    OR has_table_privilege(
      current_user, quote_ident(table_schema) || '.' || quote_ident(table_name), 'UPDATE'
    )
    OR has_table_privilege(
      current_user, quote_ident(table_schema) || '.' || quote_ident(table_name), 'DELETE'
    )
    OR has_table_privilege(
      current_user, quote_ident(table_schema) || '.' || quote_ident(table_name), 'TRUNCATE'
    )
  )
UNION ALL
SELECT 'column_write_priv' AS reason
FROM pg_catalog.pg_attribute a
JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND a.attnum > 0 AND NOT a.attisdropped
  AND pg_catalog.has_column_privilege(current_user, c.oid, a.attnum, 'INSERT, UPDATE, REFERENCES')
LIMIT 1
"""


class PostgresConnector(InProcessAsyncJobMixin, DataSourceConnector):
    """Read-only PostgreSQL connector enforcing transaction_read_only and statement_timeout."""

    def __init__(
        self,
        *,
        host: str,
        port: int = 5432,
        database: str,
        username: str,
        password: str,
        ssl: bool | str | None = None,
        default_schema: str | None = None,
        datasource_id: str = "postgres",
        connect_fn: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.database = database
        self.username = username
        self._password = password
        self.ssl = ssl
        self.default_schema = default_schema
        self.datasource_id = datasource_id
        self._connect_fn = connect_fn or asyncpg.connect

    @property
    def dialect(self) -> str:
        return "postgres"

    async def _open(self, *, timeout_seconds: int = 15) -> Any:
        safe_search_path = (
            self.default_schema
            if self.default_schema and _SAFE_SCHEMA_RE.match(self.default_schema)
            else "pg_catalog"
        )
        server_settings = {
            "default_transaction_read_only": "on",
            "statement_timeout": str(max(1, timeout_seconds) * 1000),
            "search_path": safe_search_path,
            "application_name": "chatbi_ro",
        }
        kwargs: dict[str, Any] = {
            "host": self.host,
            "port": self.port,
            "database": self.database,
            "user": self.username,
            "password": self._password,
            "timeout": max(3, min(timeout_seconds, 30)),
            "server_settings": server_settings,
        }
        if self.ssl is not None:
            kwargs["ssl"] = self.ssl
        return await self._connect_fn(**kwargs)

    async def test_connection(self) -> ConnectionTestResult:
        t0 = time.perf_counter()
        conn = None
        try:
            conn = await self._open(timeout_seconds=10)
            version_raw = await conn.fetchval("SELECT version()")
            ro_mode = await conn.fetchval("SHOW default_transaction_read_only")
            write_rows = await conn.fetch(_WRITE_PRIVILEGE_PROBE_SQL)
            error = None
            if write_rows:
                error = "Account holds write/DDL/admin privileges"
            elif str(ro_mode).lower() != "on":
                error = "Session default_transaction_read_only is disabled"
            server_version = str(version_raw).split(",")[0] if version_raw else None
            return ConnectionTestResult(
                ok=True,
                latency_ms=elapsed_ms(t0),
                server_version=server_version,
                is_read_only_verified=error is None,
                error_message=error,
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
                await conn.close()

    async def list_tables(
        self,
        schema: str | None = None,
        *,
        include_columns: bool = True,
        table_name: str | None = None,
    ) -> list[TableMeta]:
        target_schema = schema or self.default_schema
        conn = await self._open(timeout_seconds=15)
        try:
            if target_schema:
                table_rows = await conn.fetch(
                    """
                    SELECT t.table_schema, t.table_name, t.table_type,
                           COALESCE(c.reltuples::bigint, 0) AS row_estimate,
                           obj_description(c.oid, 'pg_class') AS comment
                    FROM information_schema.tables t
                    LEFT JOIN pg_namespace n ON n.nspname = t.table_schema
                    LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = t.table_name
                    WHERE t.table_schema = $1
                    ORDER BY t.table_schema, t.table_name
                    """,
                    target_schema,
                )
            else:
                table_rows = await conn.fetch(
                    """
                    SELECT t.table_schema, t.table_name, t.table_type,
                           COALESCE(c.reltuples::bigint, 0) AS row_estimate,
                           obj_description(c.oid, 'pg_class') AS comment
                    FROM information_schema.tables t
                    LEFT JOIN pg_namespace n ON n.nspname = t.table_schema
                    LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = t.table_name
                    WHERE t.table_schema NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
                    ORDER BY t.table_schema, t.table_name
                    """
                )

            col_rows = (
                []
                if not include_columns
                else await conn.fetch(
                    """
                SELECT c.table_schema, c.table_name, c.column_name, c.data_type,
                       c.is_nullable,
                       EXISTS (
                           SELECT 1
                           FROM pg_catalog.pg_constraint con
                           WHERE con.conrelid = cls.oid
                             AND con.contype = 'p'
                             AND att.attnum = ANY(con.conkey)
                       ) AS is_pk,
                       EXISTS (
                           SELECT 1
                           FROM pg_catalog.pg_partitioned_table pt
                           WHERE pt.partrelid = cls.oid
                             AND att.attnum = ANY(pt.partattrs)
                       ) AS is_partition_key,
                       pg_catalog.col_description(cls.oid, att.attnum) AS comment
                FROM information_schema.columns c
                LEFT JOIN pg_catalog.pg_namespace n
                  ON n.nspname = c.table_schema
                LEFT JOIN pg_catalog.pg_class cls
                  ON cls.relnamespace = n.oid AND cls.relname = c.table_name
                LEFT JOIN pg_catalog.pg_attribute att
                  ON att.attrelid = cls.oid
                 AND att.attname = c.column_name
                 AND att.attnum > 0
                 AND NOT att.attisdropped
                WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
                  AND ($1::text IS NULL OR c.table_schema = $1)
                  AND ($2::text IS NULL OR c.table_name = $2)
                ORDER BY c.table_schema, c.table_name, c.ordinal_position
                """,
                    target_schema,
                    table_name,
                )
            )
            cols_by_key: dict[tuple[str, str], list[ColumnMeta]] = {}
            for r in col_rows:
                key = (str(r["table_schema"]), str(r["table_name"]))
                raw_comment = r["comment"]
                cols_by_key.setdefault(key, []).append(
                    ColumnMeta(
                        name=str(r["column_name"]),
                        data_type=str(r["data_type"]),
                        nullable=str(r["is_nullable"]).upper() == "YES",
                        is_primary_key=bool(r["is_pk"]),
                        is_partition_key=bool(r["is_partition_key"]),
                        comment=str(raw_comment) if raw_comment else None,
                    )
                )

            tables: list[TableMeta] = []
            for r in table_rows:
                s_name = str(r["table_schema"])
                t_name = str(r["table_name"])
                raw_type = str(r["table_type"]).upper()
                t_type = "view" if "VIEW" in raw_type else "table"
                est = (
                    int(r["row_estimate"])
                    if r["row_estimate"] is not None and int(r["row_estimate"]) >= 0
                    else None
                )
                tables.append(
                    TableMeta(
                        schema_name=s_name,
                        table_name=t_name,
                        table_type=t_type,
                        row_estimate=est,
                        comment=str(r["comment"]) if r["comment"] else None,
                        columns=cols_by_key.get((s_name, t_name), []),
                    )
                )
            # Include catalog-visible objects outside the metadata/search-path filter,
            # including materialized views omitted by information_schema.tables.
            identities = await conn.fetch(
                """
                SELECT n.nspname, c.relname
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
                """
            )
            mark_ambiguous_names(tables, ((r["nspname"], r["relname"]) for r in identities))
            return tables
        finally:
            await conn.close()

    async def explain_query(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
    ) -> ExplainEstimate:
        bound_sql, args = bind_pg_named_params(sql, params)
        conn = await self._open(timeout_seconds=15)
        try:
            raw = await conn.fetchval(f"EXPLAIN (FORMAT JSON) {bound_sql}", *args)
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            plan = parsed[0].get("Plan", {}) if isinstance(parsed, list) and parsed else {}
            est_rows = int(plan["Plan Rows"]) if "Plan Rows" in plan else None
            est_cost = float(plan["Total Cost"]) if "Total Cost" in plan else None
            return ExplainEstimate(
                supported=True,
                estimated_rows=est_rows,
                estimated_cost=est_cost,
                raw_plan_summary=json.dumps(plan, ensure_ascii=False)[:1000],
                recommend_async=bool(est_rows and est_rows > 500_000),
            )
        except Exception as exc:
            return ExplainEstimate(
                supported=False,
                raw_plan_summary=safe_conn_error(exc),
                recommend_async=False,
            )
        finally:
            await conn.close()

    async def execute_sync(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_seconds: int = 30,
        max_rows: int = 1000,
    ) -> QueryResult:
        bound_sql, args = bind_pg_named_params(sql, params)
        bounded_timeout = max(1, min(timeout_seconds, 120))
        bounded_rows = max(1, min(max_rows, 100_000))
        t0 = time.perf_counter()
        conn = await self._open(timeout_seconds=bounded_timeout)
        try:
            async with asyncio.timeout(bounded_timeout):
                stmt = await conn.prepare(bound_sql)
                attrs = stmt.get_attributes()
                columns = [str(a.name) for a in attrs]
                col_types = [str(a.type.name) for a in attrs]
                records = await stmt.fetch(*args)
                truncated = len(records) > bounded_rows
                sliced = records[:bounded_rows]
                rows = [[to_json_safe(r[i]) for i in range(len(columns))] for r in sliced]
                return QueryResult(
                    columns=columns,
                    column_types=col_types,
                    rows=rows,
                    row_count=len(rows),
                    truncated=truncated,
                    duration_ms=elapsed_ms(t0),
                )
        finally:
            await conn.close()
