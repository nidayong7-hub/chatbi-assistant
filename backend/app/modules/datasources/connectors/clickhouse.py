"""ClickHouse read-only DataSourceConnector via HTTP interface (httpx)."""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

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

_SAFE_DB_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SAFE_PARAM_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CH_HOST_FORBIDDEN_RE = re.compile(r"[\s/@?#\\\x00-\x1f\x7f]")
_CH_ALLOWED_PRIV_RE = re.compile(r"(?i)^SELECT(?:\s*\([^)]*\))?$")
_CH_WRITE_PRIV_RE = re.compile(
    r"(?i)\b(ALL|INSERT|ALTER|CREATE|DROP|TRUNCATE|OPTIMIZE|KILL|SYSTEM|"
    r"ACCESS\s+MANAGEMENT|DICTGET|REMOTE|URL|S3|FILE|HDFS|GRANT\s+OPTION|ROLE)\b"
)


def _is_clickhouse_grants_read_only(grant_rows: list[list[Any]]) -> bool:
    """Strictly allowlist ClickHouse SELECT-only grants; fail-closed on empty/unknown."""
    if not grant_rows:
        return False
    saw_select = False
    for row in grant_rows:
        grant_str = str(row[0]).strip() if row else ""
        if not grant_str:
            continue
        upper = grant_str.upper()
        if not upper.startswith("GRANT "):
            return False
        if " ON " not in upper or "WITH GRANT OPTION" in upper:
            return False
        priv_part = grant_str[6:].split(" ON ", 1)[0].strip()
        if _CH_WRITE_PRIV_RE.search(priv_part):
            return False
        tokens = [tok.strip() for tok in priv_part.split(",") if tok.strip()]
        if not tokens:
            return False
        for tok in tokens:
            if not _CH_ALLOWED_PRIV_RE.match(tok):
                return False
            saw_select = True
    return saw_select


class ClickHouseConnector(InProcessAsyncJobMixin, DataSourceConnector):
    """Read-only ClickHouse HTTP connector enforcing readonly=2 and max_execution_time."""

    def __init__(
        self,
        *,
        host: str,
        port: int = 8123,
        database: str = "default",
        username: str = "default",
        password: str = "",
        ssl: bool = False,
        connect_ip: str | None = None,
        datasource_id: str = "clickhouse",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.host = host
        self.connect_ip = connect_ip
        self.port = port
        self.database = database
        self.username = username
        self._password = password
        self.ssl = ssl
        self.datasource_id = datasource_id
        self._transport = transport

    @property
    def dialect(self) -> str:
        return "clickhouse"

    def _build_url(self) -> httpx.URL:
        cleaned_host = self.host.strip()
        if not cleaned_host or "://" in cleaned_host or _CH_HOST_FORBIDDEN_RE.search(cleaned_host):
            raise ValueError("Invalid ClickHouse host configuration")
        if not (1 <= self.port <= 65535):
            raise ValueError("Invalid ClickHouse port configuration")
        scheme = "https" if self.ssl else "http"
        # Connect directly to SSRF-validated pinned IP when provided (prevents DNS rebinding)
        dial_host = (self.connect_ip or cleaned_host).strip("[]")
        return httpx.URL(scheme=scheme, host=dial_host, port=self.port, path="/")

    def _sanitize_error(self, exc: Exception) -> str:
        if isinstance(exc, httpx.HTTPStatusError):
            return f"ClickHouse HTTP error {exc.response.status_code}"
        if isinstance(exc, httpx.RequestError):
            return f"ClickHouse connection error ({type(exc).__name__})"
        msg = safe_conn_error(exc)
        if self._password:
            msg = msg.replace(self._password, "[REDACTED]")
        if self.username:
            msg = msg.replace(self.username, "[USER]")
        return msg

    async def _post_sql(
        self,
        sql: str,
        *,
        query_params: dict[str, Any] | None = None,
        timeout_seconds: int = 30,
        max_rows: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {
            "database": self.database,
            "default_format": "JSONCompact",
            "readonly": "2",
            "max_execution_time": str(max(1, timeout_seconds)),
        }
        if max_rows is not None:
            params["max_result_rows"] = str(max(1, max_rows + 1))
            params["result_overflow_mode"] = "break"
        if query_params:
            for key, val in query_params.items():
                if not _SAFE_PARAM_NAME_RE.match(key):
                    raise ValueError(f"Invalid ClickHouse parameter name: {key!r}")
                params[f"param_{key}"] = "" if val is None else str(val)

        headers: dict[str, str] = {
            "X-ClickHouse-User": self.username,
            "X-ClickHouse-Key": self._password,
            "Content-Type": "text/plain; charset=utf-8",
        }
        extensions: dict[str, Any] = {}
        if self.connect_ip and self.connect_ip.strip("[]") != self.host.strip("[]"):
            headers["Host"] = f"{self.host.strip()}:{self.port}"
            if self.ssl:
                extensions["sni_hostname"] = self.host.strip()
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds + 2.0, connect=5.0),
            transport=self._transport,
            follow_redirects=False,
        ) as client:
            resp = await client.post(
                self._build_url(),
                params=params,
                headers=headers,
                content=sql.encode("utf-8"),
                extensions=extensions,
            )
            resp.raise_for_status()
            return resp.json()  # type: ignore[no-any-return]

    async def test_connection(self) -> ConnectionTestResult:
        t0 = time.perf_counter()
        try:
            ver_resp = await self._post_sql("SELECT version()", timeout_seconds=10)
            ver_data = ver_resp.get("data", [])
            server_version = str(ver_data[0][0]) if ver_data and ver_data[0] else None

            ro_resp = await self._post_sql(
                "SELECT value FROM system.settings WHERE name = 'readonly'",
                timeout_seconds=10,
            )
            ro_data = ro_resp.get("data", [])
            readonly_val = int(ro_data[0][0]) if ro_data and ro_data[0] else 0

            # Fail-closed: SHOW GRANTS must succeed and contain strictly SELECT-only privileges
            try:
                grants_resp = await self._post_sql(
                    "SHOW GRANTS FOR CURRENT_USER",
                    timeout_seconds=10,
                )
            except Exception:
                return ConnectionTestResult(
                    ok=True,
                    latency_ms=elapsed_ms(t0),
                    server_version=server_version,
                    is_read_only_verified=False,
                    error_message="Unable to verify ClickHouse grants (fail-closed)",
                )

            grants_ro = _is_clickhouse_grants_read_only(grants_resp.get("data", []))
            is_ro = readonly_val in (1, 2) and grants_ro
            return ConnectionTestResult(
                ok=True,
                latency_ms=elapsed_ms(t0),
                server_version=server_version,
                is_read_only_verified=is_ro,
                error_message=None if is_ro else "ClickHouse account is not verified read-only",
            )
        except Exception as exc:
            return ConnectionTestResult(
                ok=False,
                latency_ms=elapsed_ms(t0),
                is_read_only_verified=False,
                error_message=self._sanitize_error(exc),
            )

    async def list_tables(
        self,
        schema: str | None = None,
        *,
        include_columns: bool = True,
        table_name: str | None = None,
    ) -> list[TableMeta]:
        target_db = (schema or self.database).strip()
        if not _SAFE_DB_IDENT_RE.match(target_db):
            raise ValueError(f"Invalid ClickHouse database identifier: {target_db!r}")
        t_resp = await self._post_sql(
            f"""
            SELECT database, name, engine, total_rows, comment
            FROM system.tables
            WHERE database = '{target_db}'
            ORDER BY name
            """,  # noqa: S608
            timeout_seconds=15,
        )
        c_resp = (
            {}
            if not include_columns
            else await self._post_sql(
                f"""
            SELECT database, table, name, type, is_in_primary_key, comment
            FROM system.columns
            WHERE database = '{target_db}'
              AND ({{all_tables:UInt8}} = 1 OR table = {{target_table:String}})
            ORDER BY table, position
            """,  # noqa: S608
                query_params={
                    "all_tables": int(table_name is None),
                    "target_table": table_name or "",
                },
                timeout_seconds=15,
            )
        )
        cols_by_key: dict[tuple[str, str], list[ColumnMeta]] = {}
        for r in c_resp.get("data", []):
            key = (str(r[0]), str(r[1]))
            cols_by_key.setdefault(key, []).append(
                ColumnMeta(
                    name=str(r[2]),
                    data_type=str(r[3]),
                    nullable=str(r[3]).startswith("Nullable("),
                    is_primary_key=bool(r[4]),
                    comment=str(r[5]) if r[5] else None,
                )
            )

        tables: list[TableMeta] = []
        for r in t_resp.get("data", []):
            db_name, t_name, engine = str(r[0]), str(r[1]), str(r[2]).lower()
            t_type = (
                "materialized_view"
                if "materialized" in engine
                else "view"
                if "view" in engine
                else "table"
            )
            tables.append(
                TableMeta(
                    schema_name=db_name,
                    table_name=t_name,
                    table_type=t_type,
                    row_estimate=int(r[3]) if r[3] is not None else None,
                    comment=str(r[4]) if r[4] else None,
                    columns=cols_by_key.get((db_name, t_name), []),
                )
            )
        return tables

    async def explain_query(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
    ) -> ExplainEstimate:
        try:
            resp = await self._post_sql(
                f"EXPLAIN ESTIMATE {sql}",
                query_params=params,
                timeout_seconds=15,
            )
            data = resp.get("data", [])
            est_rows = (
                sum(int(r[1]) for r in data if len(r) >= 2 and r[1] is not None) if data else None
            )
            return ExplainEstimate(
                supported=True,
                estimated_rows=est_rows,
                raw_plan_summary=json.dumps(data[:5], ensure_ascii=False)[:1000],
                recommend_async=bool(est_rows and est_rows > 1_000_000),
            )
        except Exception as exc:
            return ExplainEstimate(
                supported=False,
                raw_plan_summary=self._sanitize_error(exc),
                recommend_async=False,
            )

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
        payload = await self._post_sql(
            sql,
            query_params=params,
            timeout_seconds=bounded_timeout,
            max_rows=bounded_rows,
        )
        meta = payload.get("meta", [])
        columns = [str(m["name"]) for m in meta]
        col_types = [str(m["type"]) for m in meta]
        raw_rows = payload.get("data", [])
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
