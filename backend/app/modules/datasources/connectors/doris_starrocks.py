"""StarRocks and Apache Doris read-only DataSourceConnectors (MySQL wire protocol)."""

from __future__ import annotations

import re
from typing import Any

from app.modules.datasources.connectors.mysql import MySQLConnector

# Strict allowlist for StarRocks / Doris read-only privileges (fail-closed on unknown/role grants)
_OLAP_ALLOWED_PRIV_RE = re.compile(r"(?i)^(?:SELECT_PRIV|USAGE_PRIV)$")


def is_olap_grants_read_only(grant_lines: list[str]) -> bool:
    """Inspect StarRocks / Doris SHOW GRANTS output with a strict allowlist (fail-closed)."""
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
            return False
        priv_part = line[6:].split(" ON ", 1)[0].strip()
        tokens = [tok.strip() for tok in priv_part.split(",") if tok.strip()]
        if not tokens:
            return False
        for tok in tokens:
            if not _OLAP_ALLOWED_PRIV_RE.match(tok):
                return False
            if tok.upper() == "SELECT_PRIV":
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
