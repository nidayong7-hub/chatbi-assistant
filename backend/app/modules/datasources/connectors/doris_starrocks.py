"""StarRocks and Apache Doris read-only DataSourceConnectors (MySQL wire protocol)."""

from __future__ import annotations

import re
from typing import Any

from app.modules.datasources.connectors.mysql import MySQLConnector

# StarRocks / Doris grant keywords that permit mutations, schema changes, or admin actions
_OLAP_WRITE_PRIV_RE = re.compile(
    r"(?i)\b(ALL\s+PRIVILEGES|ADMIN_PRIV|NODE_PRIV|LOAD_PRIV|ALTER_PRIV|"
    r"CREATE_PRIV|DROP_PRIV|GRANT_PRIV|PLUGIN_PRIV|FILE_PRIV|EXPORT_PRIV|"
    r"INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|TRUNCATE|LOAD)\b"
)


def is_olap_grants_read_only(grant_lines: list[str]) -> bool:
    """Inspect StarRocks / Doris SHOW GRANTS output and return True only if strictly read-only."""
    if not grant_lines:
        return False
    has_select = False
    for raw in grant_lines:
        line = str(raw).strip()
        if not line:
            continue
        upper = line.upper()
        if "GRANT " not in upper:
            continue
        priv_part = line.split(" ON ", 1)[0]
        if _OLAP_WRITE_PRIV_RE.search(priv_part):
            return False
        if "SELECT_PRIV" in upper or "SELECT" in priv_part.upper():
            has_select = True
    return has_select


class StarRocksConnector(MySQLConnector):
    """Read-only StarRocks connector using MySQL wire protocol."""

    def __init__(
        self, *, port: int = 9030, datasource_id: str = "starrocks", **kwargs: Any
    ) -> None:
        super().__init__(port=port, datasource_id=datasource_id, **kwargs)

    @property
    def dialect(self) -> str:
        return "starrocks"

    async def _apply_session_guards(self, cursor: Any, *, timeout_seconds: int) -> None:
        await cursor.execute(f"SET query_timeout = {max(1, timeout_seconds)}")

    def _verify_grants(self, grant_lines: list[str]) -> bool:
        return is_olap_grants_read_only(grant_lines)


class DorisConnector(StarRocksConnector):
    """Read-only Apache Doris connector using MySQL wire protocol."""

    def __init__(self, *, port: int = 9030, datasource_id: str = "doris", **kwargs: Any) -> None:
        super().__init__(port=port, datasource_id=datasource_id, **kwargs)

    @property
    def dialect(self) -> str:
        return "doris"
