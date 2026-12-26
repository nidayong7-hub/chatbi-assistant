"""Factory for building concrete DataSourceConnector instances from metadata."""

from __future__ import annotations

from typing import Any

from app.core.errors import BadRequestError
from app.modules.datasources.connectors.base import DataSourceConnector
from app.modules.datasources.connectors.clickhouse import ClickHouseConnector
from app.modules.datasources.connectors.doris_starrocks import (
    DorisConnector,
    StarRocksConnector,
)
from app.modules.datasources.connectors.duckdb_sandbox import DuckDBConnector
from app.modules.datasources.connectors.mysql import MySQLConnector
from app.modules.datasources.connectors.postgres import PostgresConnector

_ENGINE_MAP: dict[str, str] = {
    "postgresql": "postgresql",
    "postgres": "postgresql",
    "pg": "postgresql",
    "mysql": "mysql",
    "mariadb": "mysql",
    "clickhouse": "clickhouse",
    "ch": "clickhouse",
    "starrocks": "starrocks",
    "doris": "doris",
    "starrocks / doris": "starrocks",
    "duckdb": "duckdb",
}

DEFAULT_PORTS: dict[str, int] = {
    "postgresql": 5432,
    "mysql": 3306,
    "clickhouse": 8123,
    "starrocks": 9030,
    "doris": 9030,
    "duckdb": 0,
}

ENGINE_DISPLAY: dict[str, dict[str, str]] = {
    "postgresql": {
        "engine": "PostgreSQL",
        "cat": "oltp",
        "abbr": "PG",
        "color": "#1D4ED8",
        "bg": "#EFF6FF",
    },
    "mysql": {
        "engine": "MySQL",
        "cat": "oltp",
        "abbr": "MY",
        "color": "#0F766E",
        "bg": "#F0FDFA",
    },
    "clickhouse": {
        "engine": "ClickHouse",
        "cat": "olap",
        "abbr": "CH",
        "color": "#B45309",
        "bg": "#FFFBEB",
    },
    "starrocks": {
        "engine": "StarRocks",
        "cat": "olap",
        "abbr": "SR",
        "color": "#4338CA",
        "bg": "#EEF2FF",
    },
    "doris": {
        "engine": "Doris",
        "cat": "olap",
        "abbr": "DR",
        "color": "#6D28D9",
        "bg": "#F5F3FF",
    },
    "duckdb": {
        "engine": "DuckDB",
        "cat": "file",
        "abbr": "DK",
        "color": "#047857",
        "bg": "#ECFDF5",
    },
}


def normalize_engine_type(raw_engine: str) -> str:
    """Normalize UI or config engine name to canonical internal engine_type."""
    key = raw_engine.strip().lower()
    if key in _ENGINE_MAP:
        return _ENGINE_MAP[key]
    raise BadRequestError(
        f"Unsupported datasource engine '{raw_engine}'",
        code="UNSUPPORTED_ENGINE",
    )


def build_connector(
    *,
    engine_type: str,
    connection_meta: dict[str, Any],
    credentials: dict[str, Any],
    datasource_id: str = "inline",
    duckdb_allowed_root: str | None = None,
) -> DataSourceConnector:
    """Instantiate the matching DataSourceConnector for a datasource record."""
    canonical = normalize_engine_type(engine_type)

    if canonical == "duckdb":
        db_path = str(connection_meta.get("db_path") or credentials.get("db_path") or "")
        if not db_path:
            raise BadRequestError("DuckDB connector requires 'db_path'", code="INVALID_CONFIG")
        return DuckDBConnector(
            db_path=db_path,
            allowed_root=duckdb_allowed_root,
            default_schema=connection_meta.get("schema"),
            datasource_id=datasource_id,
        )

    host = str(connection_meta.get("host", "")).strip()
    pinned_ip = str(connection_meta.get("pinned_ip") or "").strip() or None
    dial_host = pinned_ip or host
    port = int(connection_meta.get("port") or DEFAULT_PORTS[canonical])
    database = str(connection_meta.get("database", "")).strip()
    username = str(credentials.get("username") or connection_meta.get("username") or "").strip()
    password = str(credentials.get("password") or "")
    ssl_enabled = bool(connection_meta.get("ssl", False))
    ssl_mode = connection_meta.get("ssl_mode")
    ssl_ca = connection_meta.get("ssl_ca")

    if canonical == "postgresql":
        return PostgresConnector(
            host=dial_host,
            port=port,
            database=database,
            username=username,
            password=password,
            ssl=connection_meta.get("ssl"),
            default_schema=connection_meta.get("schema"),
            datasource_id=datasource_id,
        )
    if canonical == "mysql":
        return MySQLConnector(
            host=dial_host,
            port=port,
            database=database,
            username=username,
            password=password,
            ssl_enabled=ssl_enabled,
            ssl_mode=str(ssl_mode) if ssl_mode is not None else None,
            ssl_ca=str(ssl_ca) if ssl_ca is not None else None,
            datasource_id=datasource_id,
        )
    if canonical == "starrocks":
        return StarRocksConnector(
            host=dial_host,
            port=port,
            database=database,
            username=username,
            password=password,
            ssl_enabled=ssl_enabled,
            ssl_mode=str(ssl_mode) if ssl_mode is not None else None,
            ssl_ca=str(ssl_ca) if ssl_ca is not None else None,
            datasource_id=datasource_id,
        )
    if canonical == "doris":
        return DorisConnector(
            host=dial_host,
            port=port,
            database=database,
            username=username,
            password=password,
            ssl_enabled=ssl_enabled,
            ssl_mode=str(ssl_mode) if ssl_mode is not None else None,
            ssl_ca=str(ssl_ca) if ssl_ca is not None else None,
            datasource_id=datasource_id,
        )
    if canonical == "clickhouse":
        return ClickHouseConnector(
            host=host,
            connect_ip=pinned_ip,
            port=port,
            database=database or "default",
            username=username or "default",
            password=password,
            ssl=ssl_enabled,
            datasource_id=datasource_id,
        )

    raise BadRequestError(
        f"Unsupported datasource engine '{engine_type}'",
        code="UNSUPPORTED_ENGINE",
    )
