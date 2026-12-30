"""Tests for multi-datasource SPI connectors (DuckDB real, PG/MySQL/CH/SR/Doris mocked)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from app.core.errors import BadRequestError
from app.modules.datasources.connectors import (
    ClickHouseConnector,
    DorisConnector,
    DuckDBConnector,
    MySQLConnector,
    PostgresConnector,
    StarRocksConnector,
    build_connector,
    is_mysql_grants_read_only,
    is_olap_grants_read_only,
    normalize_engine_type,
)


def _create_sample_duckdb(path: Path) -> None:
    conn = duckdb.connect(str(path))
    conn.execute("CREATE SCHEMA sandbox_u1")
    conn.execute("CREATE TABLE sandbox_u1.sales (id INT, city VARCHAR, amount DOUBLE)")
    conn.executemany(
        "INSERT INTO sandbox_u1.sales VALUES (?, ?, ?)",
        [(i, f"city_{i}", float(i * 100)) for i in range(1, 21)],
    )
    conn.close()


async def test_duckdb_connector_end_to_end_and_locked_down(tmp_path: Path) -> None:
    db_file = tmp_path / "sandbox.duckdb"
    _create_sample_duckdb(db_file)
    secret_csv = tmp_path / "secret.csv"
    secret_csv.write_text("a,b\n1,2\n")

    connector = DuckDBConnector(db_path=db_file, default_schema="sandbox_u1", datasource_id="dk1")
    assert connector.dialect == "duckdb"

    probe = await connector.test_connection()
    assert probe.ok is True
    assert probe.is_read_only_verified is True
    assert probe.server_version is not None

    tables = await connector.list_tables()
    assert len(tables) == 1
    assert tables[0].schema_name == "sandbox_u1"
    assert tables[0].table_name == "sales"
    assert tables[0].row_estimate == 20
    assert [c.name for c in tables[0].columns] == ["id", "city", "amount"]

    explain = await connector.explain_query("SELECT * FROM sandbox_u1.sales")
    assert explain.supported is True

    res = await connector.execute_sync(
        "SELECT id, city, amount FROM sandbox_u1.sales ORDER BY id",
        max_rows=5,
    )
    assert res.row_count == 5
    assert res.truncated is True
    assert res.columns == ["id", "city", "amount"]

    # Parameter binding works on DuckDB
    pres = await connector.execute_sync(
        "SELECT id, city FROM sandbox_u1.sales WHERE id = $target_id",
        params={"target_id": 3},
        max_rows=5,
    )
    assert pres.rows == [[3, "city_3"]]

    # Path escaping allowed_root MUST be blocked before opening DuckDB
    escaped = DuckDBConnector(
        db_path=db_file,
        allowed_root=tmp_path / "other_sandbox_root",
        datasource_id="dk_escape",
    )
    with pytest.raises(PermissionError):
        await escaped.execute_sync("SELECT 1")

    # External access MUST be disabled inside DuckDB sandbox
    with pytest.raises(Exception):  # noqa: B017
        await connector.execute_sync(f"SELECT * FROM read_csv_auto('{secret_csv}')")  # noqa: S608

    # Async SPI (submit -> poll -> fetch)
    handle = await connector.submit_async(
        "SELECT COUNT(*) AS cnt FROM sandbox_u1.sales",
        max_rows=10,
    )
    for _ in range(50):
        st = await connector.poll_async(handle)
        if st.state in ("succeeded", "failed", "timed_out", "cancelled"):
            break
        await asyncio.sleep(0.02)
    assert st.state == "succeeded"
    ares = await connector.fetch_async_result(handle)
    assert ares.rows == [[20]]


class _FakePgConn:
    def __init__(self, ro_mode: str, write_rows: list[dict[str, Any]]) -> None:
        self._ro_mode = ro_mode
        self._write_rows = write_rows
        self.closed = False

    async def fetchval(self, sql: str) -> Any:
        if "version()" in sql:
            return "PostgreSQL 16.2 on x86_64-pc-linux-gnu, compiled by gcc"
        if "default_transaction_read_only" in sql:
            return self._ro_mode
        return None

    async def fetch(self, _sql: str, *_args: Any) -> list[dict[str, Any]]:
        return self._write_rows

    async def close(self) -> None:
        self.closed = True


async def test_postgres_connector_read_only_verification() -> None:
    async def _connect_ro(**_kw: Any) -> _FakePgConn:
        return _FakePgConn("on", [])

    pg_ro = PostgresConnector(
        host="10.0.0.1",
        database="dw",
        username="bi_ro",
        password="secret",
        connect_fn=_connect_ro,
    )
    res_ro = await pg_ro.test_connection()
    assert res_ro.ok is True
    assert res_ro.is_read_only_verified is True
    assert res_ro.server_version == "PostgreSQL 16.2 on x86_64-pc-linux-gnu"

    async def _connect_rw(**_kw: Any) -> _FakePgConn:
        return _FakePgConn("on", [{"reason": "table_write_priv"}])

    pg_rw = PostgresConnector(
        host="10.0.0.1",
        database="dw",
        username="bi_admin",
        password="secret",
        connect_fn=_connect_rw,
    )
    res_rw = await pg_rw.test_connection()
    assert res_rw.ok is True
    assert res_rw.is_read_only_verified is False

    async def _connect_fail(**_kw: Any) -> None:
        raise ConnectionError("password=supersecret failed")

    pg_fail = PostgresConnector(
        host="10.0.0.1",
        database="dw",
        username="bi_ro",
        password="secret",
        connect_fn=_connect_fail,
    )
    res_fail = await pg_fail.test_connection()
    assert res_fail.ok is False
    assert "supersecret" not in (res_fail.error_message or "")

    # Verify search_path pinning, DB/column write priv probe, and named param binding
    captured_settings: dict[str, Any] = {}
    bound_calls: list[tuple[str, tuple[Any, ...]]] = []

    class _RecordingStmt:
        def get_attributes(self) -> list[Any]:
            return []

        async def fetch(self, *args: Any) -> list[Any]:
            bound_calls.append(("fetch", args))
            return []

    class _RecordingPgConn(_FakePgConn):
        async def prepare(self, sql: str) -> _RecordingStmt:
            bound_calls.append((sql, ()))
            return _RecordingStmt()

    async def _connect_record(**kw: Any) -> _RecordingPgConn:
        captured_settings.update(kw.get("server_settings", {}))
        return _RecordingPgConn("on", [])

    pg_param = PostgresConnector(
        host="10.0.0.1",
        database="dw",
        username="bi_ro",
        password="secret",
        default_schema="dw_sales",
        connect_fn=_connect_record,
    )
    await pg_param.execute_sync(
        "SELECT id FROM orders WHERE region = :region AND note != ':ignored'",
        params={"region": "east"},
    )
    assert captured_settings["default_transaction_read_only"] == "on"
    assert captured_settings["search_path"] == "dw_sales"
    assert "$1" in bound_calls[0][0]
    assert "':ignored'" in bound_calls[0][0]
    assert bound_calls[1] == ("fetch", ("east",))

    from app.modules.datasources.connectors.postgres import _WRITE_PRIVILEGE_PROBE_SQL

    assert "has_database_privilege" in _WRITE_PRIVILEGE_PROBE_SQL
    assert "pg_catalog.pg_attribute" in _WRITE_PRIVILEGE_PROBE_SQL
    assert (
        "pg_catalog.has_column_privilege(current_user, c.oid, a.attnum,"
        in _WRITE_PRIVILEGE_PROBE_SQL
    )
    assert "'INSERT, UPDATE, REFERENCES'" in _WRITE_PRIVILEGE_PROBE_SQL
    assert "grantee =" not in _WRITE_PRIVILEGE_PROBE_SQL


@pytest.mark.parametrize(
    ("mode", "rows", "expected_error"),
    [
        ("on", [{"reason": "column_write_priv"}], "Account holds write/DDL/admin privileges"),
        ("off", [], "Session default_transaction_read_only is disabled"),
    ],
)
async def test_postgres_account_and_session_readonly_checks(
    mode: str, rows: list[dict[str, str]], expected_error: str
) -> None:
    async def connect(**kwargs: Any) -> _FakePgConn:
        assert kwargs["server_settings"]["default_transaction_read_only"] == "on"
        return _FakePgConn(mode, rows)

    pg = PostgresConnector(
        host="test", database="warehouse", username="reader", password="", connect_fn=connect
    )
    result = await pg.test_connection()
    assert result.ok and not result.is_read_only_verified
    assert result.error_message == expected_error


def test_mysql_and_olap_grant_parsers() -> None:
    assert is_mysql_grants_read_only(
        ["GRANT USAGE ON *.* TO `ro`@`%`", "GRANT SELECT ON `dw`.* TO `ro`@`%`"]
    )
    assert not is_mysql_grants_read_only(["GRANT USAGE ON *.* TO `ro`@`%`"])
    assert not is_mysql_grants_read_only(["GRANT ALL PRIVILEGES ON *.* TO `root`@`%`"])
    assert not is_mysql_grants_read_only(["GRANT SELECT, INSERT ON `dw`.* TO `rw`@`%`"])
    assert not is_mysql_grants_read_only(["GRANT SELECT ON `dw`.* TO `ro`@`%` WITH GRANT OPTION"])
    assert not is_mysql_grants_read_only(["GRANT `writer_role`@`%` TO `u`@`%`"])
    assert not is_mysql_grants_read_only(["GRANT SELECT, UNKNOWN_PRIV ON `dw`.* TO `u`@`%`"])

    assert is_olap_grants_read_only(["GRANT Select_priv ON default_cluster:dw.* TO 'ro'@'%'"])
    assert is_olap_grants_read_only(
        ["GRANT Usage_priv, Select_priv ON default_cluster:dw.* TO 'ro'@'%'"]
    )
    assert not is_olap_grants_read_only(
        ["GRANT Select_priv, Load_priv ON default_cluster:dw.* TO 'rw'@'%'"]
    )
    assert not is_olap_grants_read_only(["GRANT Admin_priv ON *.*.* TO 'admin'@'%'"])
    assert not is_olap_grants_read_only(["GRANT Select_priv, Custom_priv ON db.* TO 'u'@'%'"])


def test_mysql_tls_context_and_rejections() -> None:
    import ssl

    from app.modules.datasources.connectors.mysql import build_mysql_ssl_context

    assert build_mysql_ssl_context(use_ssl=False, ssl_mode=None) is None

    ctx_full = build_mysql_ssl_context(use_ssl=True, ssl_mode="verify_full")
    assert ctx_full is not None
    assert ctx_full.minimum_version == ssl.TLSVersion.TLSv1_2
    assert ctx_full.verify_mode == ssl.CERT_REQUIRED
    assert ctx_full.check_hostname is True

    ctx_ca = build_mysql_ssl_context(use_ssl=True, ssl_mode="verify_ca")
    assert ctx_ca is not None
    assert ctx_ca.check_hostname is False

    with pytest.raises(BadRequestError):
        build_mysql_ssl_context(use_ssl=True, ssl_mode="disabled")
    with pytest.raises(BadRequestError):
        build_mysql_ssl_context(use_ssl=True, ssl_mode="insecure_no_verify")


class _FakeCursor:
    def __init__(self, version: str, grants: list[str]) -> None:
        self._version = version
        self._grants = grants
        self._last = ""
        self.description = [("city", "VARCHAR"), ("gmv", "DOUBLE")]

    async def __aenter__(self) -> _FakeCursor:
        return self

    async def __aexit__(self, *_args: object) -> None:
        pass

    async def execute(self, sql: str, *_args: Any) -> None:
        self._last = sql

    async def fetchone(self) -> tuple[Any, ...]:
        return (self._version,)

    async def fetchall(self) -> list[tuple[Any, ...]]:
        return [(g,) for g in self._grants]

    async def fetchmany(self, _n: int) -> list[tuple[Any, ...]]:
        return [("Shanghai", 100.5), ("Hangzhou", 200.0)]


class _FakeMysqlConn:
    def __init__(self, version: str, grants: list[str]) -> None:
        self._version = version
        self._grants = grants

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._version, self._grants)

    def close(self) -> None:
        pass


async def test_mysql_starrocks_doris_connectors() -> None:
    async def _mysql_ro(**_kw: Any) -> _FakeMysqlConn:
        return _FakeMysqlConn("8.0.36", ["GRANT SELECT ON `dw`.* TO `ro`@`%`"])

    my = MySQLConnector(host="h", database="dw", username="ro", password="p", connect_fn=_mysql_ro)
    assert my.dialect == "mysql"
    assert (await my.test_connection()).is_read_only_verified is True
    q = await my.execute_sync("SELECT city, gmv FROM orders", max_rows=10)
    assert q.row_count == 2

    async def _sr_rw(**_kw: Any) -> _FakeMysqlConn:
        return _FakeMysqlConn("3.2.0", ["GRANT Select_priv, Alter_priv ON db.* TO 'u'@'%'"])

    sr = StarRocksConnector(host="h", database="dw", username="u", password="p", connect_fn=_sr_rw)
    assert sr.dialect == "starrocks"
    res_sr = await sr.test_connection()
    assert res_sr.ok is True
    assert res_sr.is_read_only_verified is False

    async def _doris_ro(**_kw: Any) -> _FakeMysqlConn:
        return _FakeMysqlConn("2.1.0", ["GRANT Select_priv ON default_cluster:dw.* TO 'ro'@'%'"])

    dr = DorisConnector(host="h", database="dw", username="ro", password="p", connect_fn=_doris_ro)
    assert dr.dialect == "doris"
    assert (await dr.test_connection()).is_read_only_verified is True


async def test_clickhouse_connector_with_mock_transport() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        sql = request.content.decode("utf-8")
        assert request.url.params.get("readonly") == "2"
        if "SELECT version()" in sql:
            return httpx.Response(
                200, json={"meta": [{"name": "version()", "type": "String"}], "data": [["24.8.1"]]}
            )
        if "system.settings" in sql:
            return httpx.Response(
                200, json={"meta": [{"name": "value", "type": "String"}], "data": [["2"]]}
            )
        if "SHOW GRANTS" in sql:
            return httpx.Response(
                200,
                json={
                    "meta": [{"name": "grant", "type": "String"}],
                    "data": [["GRANT SELECT ON dw.* TO bi_ro"]],
                },
            )
        if "EXPLAIN ESTIMATE" in sql:
            return httpx.Response(
                200,
                json={
                    "meta": [
                        {"name": "database", "type": "String"},
                        {"name": "rows", "type": "UInt64"},
                    ],
                    "data": [["dw", 1200]],
                },
            )
        return httpx.Response(
            200,
            json={
                "meta": [{"name": "city", "type": "String"}, {"name": "cnt", "type": "UInt64"}],
                "data": [["Shanghai", 5], ["Beijing", 3], ["Suzhou", 1]],
            },
        )

    ch = ClickHouseConnector(
        host="ch.internal",
        database="dw",
        username="bi_ro",
        password="pw",
        transport=httpx.MockTransport(_handler),
    )
    assert ch.dialect == "clickhouse"
    probe = await ch.test_connection()
    assert probe.ok is True
    assert probe.is_read_only_verified is True
    assert probe.server_version == "24.8.1"

    exp_res = await ch.explain_query("SELECT city FROM orders")
    assert exp_res.estimated_rows == 1200

    res = await ch.execute_sync("SELECT city, cnt FROM orders", max_rows=2)
    assert res.row_count == 2
    assert res.truncated is True
    assert json.loads(json.dumps(res.rows)) == [["Shanghai", 5], ["Beijing", 3]]

    # ClickHouse SHOW GRANTS failure MUST fail-closed (is_read_only_verified=False)
    def _grants_fail_handler(request: httpx.Request) -> httpx.Response:
        sql = request.content.decode("utf-8")
        if "SELECT version()" in sql:
            return httpx.Response(200, json={"meta": [], "data": [["24.8.1"]]})
        if "system.settings" in sql:
            return httpx.Response(200, json={"meta": [], "data": [["2"]]})
        return httpx.Response(403, text="ACCESS_DENIED secret_token_123")

    ch_fail = ClickHouseConnector(
        host="ch.internal",
        database="dw",
        username="bi_ro",
        password="my_ch_password",
        transport=httpx.MockTransport(_grants_fail_handler),
    )
    probe_fail = await ch_fail.test_connection()
    assert probe_fail.ok is True
    assert probe_fail.is_read_only_verified is False
    assert "my_ch_password" not in (probe_fail.error_message or "")

    # ClickHouse rejects invalid host URL smuggling
    ch_bad = ClickHouseConnector(host="user:pass@evil.com/path", database="dw")
    bad_probe = await ch_bad.test_connection()
    assert bad_probe.ok is False

    # ClickHouse pinned IP sends TCP URL to pinned IP while preserving Host header
    seen_hosts: list[tuple[str, str]] = []

    def _pin_handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append((request.url.host, request.headers.get("host", "")))
        return httpx.Response(200, json={"meta": [{"name": "x", "type": "Int32"}], "data": [[1]]})

    ch_pinned = ClickHouseConnector(
        host="ch.internal",
        connect_ip="10.0.0.55",
        port=8123,
        database="dw",
        username="bi_ro",
        password="pw",
        transport=httpx.MockTransport(_pin_handler),
    )
    await ch_pinned.execute_sync("SELECT 1")
    assert seen_hosts == [("10.0.0.55", "ch.internal:8123")]


def test_connector_factory_normalization() -> None:
    assert normalize_engine_type("PostgreSQL") == "postgresql"
    assert normalize_engine_type("MySQL") == "mysql"
    assert normalize_engine_type("ClickHouse") == "clickhouse"
    assert normalize_engine_type("StarRocks") == "starrocks"
    assert normalize_engine_type("Doris") == "doris"
    assert normalize_engine_type("DuckDB") == "duckdb"

    with pytest.raises(BadRequestError):
        normalize_engine_type("OracleDB")

    conn = build_connector(
        engine_type="ClickHouse",
        connection_meta={"host": "10.0.0.2", "port": 8123, "database": "dw"},
        credentials={"username": "ro", "password": "pw"},
    )
    assert isinstance(conn, ClickHouseConnector)


@pytest.mark.parametrize(
    ("other_schema", "other_name", "qualified_collision"),
    [("archive", "Orders", False), ("reporting", "ORDERS", True)],
)
async def test_postgres_default_schema_checks_wider_catalog(
    other_schema: str, other_name: str, qualified_collision: bool
) -> None:
    class Catalog(_FakePgConn):
        async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
            if "information_schema.tables t" in sql:
                assert args == ("reporting",)
                return [
                    dict(
                        table_schema="reporting",
                        table_name="orders",
                        table_type="BASE TABLE",
                        row_estimate=1,
                        comment=None,
                    )
                ]
            if "information_schema.columns c" in sql:
                return []
            assert "FROM pg_catalog.pg_class" in sql and not args
            return [
                dict(nspname="reporting", relname="orders"),
                dict(nspname=other_schema, relname=other_name),
            ]

    async def connect(**_kw: Any) -> Catalog:
        return Catalog("on", [])

    connector = PostgresConnector(
        host="test",
        database="warehouse",
        username="reader",
        password="",
        default_schema="reporting",
        connect_fn=connect,
    )
    (table,) = await connector.list_tables()
    assert table.ambiguous_bare_name
    assert table.ambiguous_qualified_name == qualified_collision


async def test_postgres_list_tables_comments_pk_and_partition_via_pg_catalog() -> None:
    """Read-only PG accounts must get Chinese comments, PKs, and partition keys via pg_catalog."""
    seen_col_sql: list[tuple[str, tuple[Any, ...]]] = []

    class _RichCatalog(_FakePgConn):
        async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
            if "information_schema.tables t" in sql:
                assert args == ("public",)
                return [
                    dict(
                        table_schema="public",
                        table_name="dws_sales_orders",
                        table_type="BASE TABLE",
                        row_estimate=110,
                        comment="销售订单汇总宽表",
                    )
                ]
            if "information_schema.columns c" in sql:
                seen_col_sql.append((sql, args))
                return [
                    dict(
                        table_schema="public",
                        table_name="dws_sales_orders",
                        column_name="order_id",
                        data_type="character varying",
                        is_nullable="NO",
                        is_pk=True,
                        is_partition_key=False,
                        comment="订单编号",
                    ),
                    dict(
                        table_schema="public",
                        table_name="dws_sales_orders",
                        column_name="pay_date",
                        data_type="date",
                        is_nullable="NO",
                        is_pk=False,
                        is_partition_key=True,
                        comment="订单支付日期",
                    ),
                ]
            return [dict(nspname="public", relname="dws_sales_orders")]

    async def connect(**_kw: Any) -> _RichCatalog:
        return _RichCatalog("on", [])

    connector = PostgresConnector(
        host="test",
        database="chatbi_sales_biz",
        username="chatbi_ro",
        password="",
        default_schema="public",
        connect_fn=connect,
    )
    (table,) = await connector.list_tables()
    assert len(seen_col_sql) == 1
    col_sql, col_args = seen_col_sql[0]
    assert col_args == ("public", None)
    assert "pg_catalog.pg_constraint" in col_sql
    assert "pg_catalog.pg_partitioned_table" in col_sql
    assert "pg_catalog.col_description" in col_sql
    assert "information_schema.table_constraints" not in col_sql

    assert table.comment == "销售订单汇总宽表"
    assert table.row_estimate == 110
    assert table.columns[0].comment == "订单编号"
    assert table.columns[0].is_primary_key is True
    assert table.columns[0].is_partition_key is False
    assert table.columns[1].comment == "订单支付日期"
    assert table.columns[1].is_primary_key is False
    assert table.columns[1].is_partition_key is True

    # Ensure include_columns=False skips the column introspection query
    seen_col_sql.clear()
    (catalog_table,) = await connector.list_tables(include_columns=False)
    assert seen_col_sql == []
    assert catalog_table.columns == []
