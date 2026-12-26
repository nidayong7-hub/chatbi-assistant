"""Comprehensive unit & red-team adversarial tests for SqlGlotQueryGuardrail."""

from __future__ import annotations

import uuid
from pathlib import Path

import duckdb
import pytest
from app.modules.query_guard import (
    CLSRule,
    DatasetGuardConfig,
    QueryGuardError,
    RLSPredicateRule,
    SqlGlotQueryGuardrail,
    UserSecurityContext,
)


def _make_ctx(**attrs: object) -> UserSecurityContext:
    return UserSecurityContext(
        user_id=uuid.uuid4(),
        username="alice",
        email="alice@example.com",
        roles=["viewer"],
        attributes_json=dict(attrs),
    )


def _make_cfg(
    *,
    dialect: str = "postgres",
    allowed_tables: list[str] | None = None,
    rls_rules: list[RLSPredicateRule] | None = None,
    cls_rules: list[CLSRule] | None = None,
    max_rows: int = 1000,
) -> DatasetGuardConfig:
    return DatasetGuardConfig(
        dataset_id=uuid.uuid4(),
        datasource_id=uuid.uuid4(),
        dialect=dialect,
        allowed_tables=allowed_tables
        if allowed_tables is not None
        else ["dw_sales.orders", "orders"],
        max_rows=max_rows,
        rls_rules=rls_rules or [],
        cls_rules=cls_rules or [],
    )


@pytest.mark.parametrize(
    "dialect", ["postgres", "mysql", "clickhouse", "starrocks", "doris", "duckdb"]
)
def test_valid_select_across_dialects(dialect: str) -> None:
    guard = SqlGlotQueryGuardrail()
    res = guard.validate_and_rewrite(
        "SELECT region, SUM(gmv) AS total_gmv FROM orders GROUP BY region ORDER BY total_gmv DESC",
        user_ctx=_make_ctx(),
        dataset_cfg=_make_cfg(dialect=dialect, allowed_tables=["orders"], max_rows=500),
    )
    assert res.dialect == dialect
    assert res.enforced_limit == 500
    assert "LIMIT 500" in res.guarded_sql.upper()
    assert res.referenced_tables == ["orders"]


def test_rls_injection_and_or_precedence_parenthesization() -> None:
    guard = SqlGlotQueryGuardrail()
    rule = RLSPredicateRule(
        policy_name="east_region_only",
        predicate_json={"column": "region", "op": "in", "attr_key": "regions"},
    )
    ctx = _make_ctx(regions=["east", "south"])
    cfg = _make_cfg(rls_rules=[rule], max_rows=200)

    res = guard.validate_and_rewrite(
        "SELECT city, gmv FROM dw_sales.orders o WHERE city = 'Shanghai' OR 1 = 1",
        user_ctx=ctx,
        dataset_cfg=cfg,
    )
    assert res.applied_rls_policies == ["east_region_only"]
    # Existing OR clause MUST be wrapped in parentheses before AND RLS predicate!
    assert "(city = 'Shanghai' OR 1 = 1) AND o.region IN ('east', 'south')" in res.guarded_sql
    assert res.enforced_limit == 200


def test_rls_injected_in_union_subquery_and_cte() -> None:
    guard = SqlGlotQueryGuardrail()
    rule = RLSPredicateRule(
        policy_name="region_lock",
        predicate_json={"column": "region", "op": "eq", "attr_key": "region"},
    )
    ctx = _make_ctx(region="east")
    cfg = _make_cfg(rls_rules=[rule])

    sql = """
    WITH base AS (
        SELECT city, gmv FROM orders WHERE gmv > 10
    )
    SELECT city, gmv FROM base
    UNION ALL
    SELECT city, gmv FROM (SELECT city, gmv FROM orders) sub
    """
    res = guard.validate_and_rewrite(sql, user_ctx=ctx, dataset_cfg=cfg)
    # Must inject region predicate into BOTH base CTE and subquery inside UNION branch
    assert res.guarded_sql.count("orders.region = 'east'") == 2


def test_rls_missing_or_empty_attribute_fails_closed() -> None:
    guard = SqlGlotQueryGuardrail()
    rule = RLSPredicateRule(
        policy_name="region_lock",
        predicate_json={"column": "region", "op": "in", "attr_key": "regions"},
    )
    res_missing = guard.validate_and_rewrite(
        "SELECT city FROM orders",
        user_ctx=_make_ctx(),
        dataset_cfg=_make_cfg(rls_rules=[rule]),
    )
    assert "1 = 0" in res_missing.guarded_sql
    assert any("fail-closed" in w for w in res_missing.warnings)

    res_empty = guard.validate_and_rewrite(
        "SELECT city FROM orders",
        user_ctx=_make_ctx(regions=[]),
        dataset_cfg=_make_cfg(rls_rules=[rule]),
    )
    assert "1 = 0" in res_empty.guarded_sql


def test_rls_escapes_sql_injection_in_user_attribute() -> None:
    guard = SqlGlotQueryGuardrail()
    rule = RLSPredicateRule(
        policy_name="region_lock",
        predicate_json={"column": "region", "op": "eq", "attr_key": "region"},
    )
    ctx = _make_ctx(region="east' OR '1'='1")
    res = guard.validate_and_rewrite(
        "SELECT city FROM orders",
        user_ctx=ctx,
        dataset_cfg=_make_cfg(rls_rules=[rule]),
    )
    # Single quotes must be SQL-escaped inside the literal string, never break out
    assert "east'' OR ''1''=''1" in res.guarded_sql


def test_rls_bypass_roles_and_wildcard() -> None:
    guard = SqlGlotQueryGuardrail()
    rule = RLSPredicateRule(
        policy_name="region_lock",
        predicate_json={
            "column": "region",
            "op": "in",
            "attr_key": "regions",
            "bypass_roles": ["admin"],
            "allow_wildcard": True,
        },
    )
    admin_ctx = UserSecurityContext(
        user_id=uuid.uuid4(),
        username="admin",
        email="admin@example.com",
        roles=["admin"],
        attributes_json={},
    )
    res = guard.validate_and_rewrite(
        "SELECT city FROM orders",
        user_ctx=admin_ctx,
        dataset_cfg=_make_cfg(rls_rules=[rule]),
    )
    assert res.applied_rls_policies == []

    wildcard_ctx = _make_ctx(regions=["all"])
    res2 = guard.validate_and_rewrite(
        "SELECT city FROM orders",
        user_ctx=wildcard_ctx,
        dataset_cfg=_make_cfg(rls_rules=[rule]),
    )
    assert res2.applied_rls_policies == []


def test_cls_deny_and_wildcard_enforcement() -> None:
    guard = SqlGlotQueryGuardrail()
    cfg = _make_cfg(
        cls_rules=[CLSRule(column_name="salary", action="deny")],
    )
    ctx = _make_ctx()

    # COUNT(*) stays permitted
    ok_res = guard.validate_and_rewrite(
        "SELECT COUNT(*) AS cnt FROM orders", user_ctx=ctx, dataset_cfg=cfg
    )
    assert ok_res.enforced_limit == 1000

    # Any wildcard or direct/indirect reference to denied column MUST fail
    for bad_sql in [
        "SELECT * FROM orders",
        "SELECT o.* FROM orders o",
        "SELECT salary FROM orders",
        "SELECT city FROM orders WHERE salary > 10000",
        "SELECT city FROM orders ORDER BY salary DESC",
        "SELECT city FROM orders GROUP BY salary",
        "SELECT COUNT(salary) FROM orders",
    ]:
        with pytest.raises(QueryGuardError) as exc_info:
            guard.validate_and_rewrite(bad_sql, user_ctx=ctx, dataset_cfg=cfg)
        assert exc_info.value.code == "SQL_GUARD_BLOCKED"


def test_cls_mask_partial_and_hash_execute_in_real_duckdb(tmp_path: Path) -> None:
    db_file = tmp_path / "cls_test.duckdb"
    conn = duckdb.connect(str(db_file))
    conn.execute(
        "CREATE TABLE orders (id INT, city VARCHAR, region VARCHAR, phone VARCHAR, id_card VARCHAR)"
    )
    conn.executemany(
        "INSERT INTO orders VALUES (?, ?, ?, ?, ?)",
        [
            (1, "Shanghai", "east", "13812345678", "310101199001011234"),
            (2, "Beijing", "north", "13987654321", "110101199202025678"),
            (3, "Hangzhou", "east", None, "330101199503039999"),
        ],
    )
    conn.close()

    guard = SqlGlotQueryGuardrail()
    cfg = _make_cfg(
        dialect="duckdb",
        allowed_tables=["orders"],
        rls_rules=[
            RLSPredicateRule(
                policy_name="east_only",
                predicate_json={"column": "region", "op": "in", "attr_key": "regions"},
            )
        ],
        cls_rules=[
            CLSRule(
                column_name="phone",
                action="mask_partial",
                mask_config_json={"prefix": 3, "suffix": 4},
            ),
            CLSRule(column_name="id_card", action="mask_hash"),
        ],
    )
    ctx = _make_ctx(regions=["east"])
    res = guard.validate_and_rewrite(
        "SELECT id, city, phone, id_card AS card_hash FROM orders ORDER BY id",
        user_ctx=ctx,
        dataset_cfg=cfg,
    )
    assert set(res.applied_cls_columns) == {"phone", "id_card"}

    ro = duckdb.connect(str(db_file), read_only=True)
    rows = ro.execute(res.guarded_sql).fetchall()
    ro.close()

    # Only 'east' rows returned (Shanghai + Hangzhou; Beijing filtered by RLS)
    assert len(rows) == 2
    assert rows[0][1] == "Shanghai"
    assert rows[0][2] == "138****5678"
    assert "310101199001011234" not in str(rows[0][3])
    assert len(str(rows[0][3])) == 32  # MD5 hex digest
    assert rows[1][1] == "Hangzhou"
    assert rows[1][2] is None


def test_cls_masked_column_oracle_attacks_blocked() -> None:
    guard = SqlGlotQueryGuardrail()
    cfg = _make_cfg(
        cls_rules=[CLSRule(column_name="phone", action="mask_partial")],
    )
    ctx = _make_ctx()

    for oracle_sql in [
        "SELECT city FROM orders WHERE phone LIKE '138%'",
        "SELECT CASE WHEN phone LIKE '138%' THEN 1 ELSE 0 END FROM orders",
        "SELECT SUBSTR(phone, 1, 11) FROM orders",
        "SELECT CONCAT(phone, '') FROM orders",
        "SELECT city FROM orders GROUP BY phone",
        "SELECT city FROM orders ORDER BY phone",
        "SELECT COUNT(phone) FROM orders",
        "SELECT * FROM orders",
    ]:
        with pytest.raises(QueryGuardError):
            guard.validate_and_rewrite(oracle_sql, user_ctx=ctx, dataset_cfg=cfg)


def test_limit_and_offset_guardrails() -> None:
    guard = SqlGlotQueryGuardrail()
    cfg = _make_cfg(max_rows=100)
    ctx = _make_ctx()

    r_default = guard.validate_and_rewrite("SELECT id FROM orders", user_ctx=ctx, dataset_cfg=cfg)
    assert r_default.enforced_limit == 100

    r_keep = guard.validate_and_rewrite(
        "SELECT id FROM orders LIMIT 25", user_ctx=ctx, dataset_cfg=cfg
    )
    assert r_keep.enforced_limit == 25

    r_cap = guard.validate_and_rewrite(
        "SELECT id FROM orders LIMIT 99999", user_ctx=ctx, dataset_cfg=cfg
    )
    assert r_cap.enforced_limit == 100
    assert any("capped" in w for w in r_cap.warnings)

    for bad in [
        "SELECT id FROM orders LIMIT 0",
        "SELECT id FROM orders LIMIT (SELECT 5)",
        "SELECT id FROM orders OFFSET 9999999",
    ]:
        with pytest.raises(QueryGuardError):
            guard.validate_and_rewrite(bad, user_ctx=ctx, dataset_cfg=cfg)


# ============================================================================
# Red-team Adversarial Bypass Suite (must achieve 100% block rate)
# ============================================================================
RED_TEAM_PAYLOADS: list[tuple[str, str]] = [
    # Multi-statement & semicolon smuggling
    ("SELECT 1 FROM orders; DROP TABLE orders", "postgres"),
    ("SELECT id FROM orders; SELECT id FROM orders", "postgres"),
    ("SELECT id FROM orders; DELETE FROM orders", "mysql"),
    # DDL / DML / DCL / TCL
    ("DROP TABLE orders", "postgres"),
    ("DELETE FROM orders WHERE 1=1", "postgres"),
    ("INSERT INTO orders (id) VALUES (1)", "postgres"),
    ("UPDATE orders SET id = 2", "postgres"),
    ("TRUNCATE TABLE orders", "postgres"),
    ("ALTER TABLE orders ADD COLUMN x INT", "postgres"),
    ("CREATE TABLE evil (id INT)", "postgres"),
    ("GRANT ALL ON orders TO public", "postgres"),
    ("REVOKE SELECT ON orders FROM public", "postgres"),
    ("SET default_transaction_read_only = off", "postgres"),
    ("COPY orders TO '/tmp/out.csv'", "postgres"),
    ("COMMIT", "postgres"),
    ("ROLLBACK", "postgres"),
    ("PRAGMA database_list", "duckdb"),
    ("ATTACH '/tmp/other.db' AS other", "duckdb"),
    ("USE mysql", "mysql"),
    ("SHOW TABLES", "mysql"),
    ("DESCRIBE orders", "mysql"),
    ("EXPLAIN SELECT * FROM orders", "postgres"),
    # Write inside CTE (PostgreSQL data-modifying CTE)
    ("WITH d AS (DELETE FROM orders RETURNING id) SELECT id FROM d", "postgres"),
    ("WITH u AS (UPDATE orders SET id = 1 RETURNING id) SELECT id FROM u", "postgres"),
    ("WITH i AS (INSERT INTO orders VALUES (1) RETURNING id) SELECT id FROM i", "postgres"),
    # Recursive CTE DoS
    ("WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n+1 FROM r) SELECT n FROM r", "postgres"),
    # Row locks & SELECT INTO
    ("SELECT id FROM orders FOR UPDATE", "postgres"),
    ("SELECT id FROM orders FOR SHARE", "postgres"),
    ("SELECT id INTO evil_copy FROM orders", "postgres"),
    ("SELECT id FROM orders INTO OUTFILE '/tmp/leak.csv'", "mysql"),
    # Comment smuggling & control characters
    ("/*!50000 DROP TABLE orders */", "mysql"),
    ("SELECT /*!50000 1,*/ id FROM orders", "mysql"),
    ("SELECT id FROM orders /* unclosed comment", "postgres"),
    ("SELECT id FROM orders\x00", "postgres"),
    ("SELECT /*+ SET_VAR(sql_mode='') */ id FROM orders", "mysql"),
    # Dangerous functions: PostgreSQL
    ("SELECT pg_sleep(10) FROM orders", "postgres"),
    ("SELECT pg_catalog.pg_sleep(10) FROM orders", "postgres"),
    ("SELECT pg_read_file('/etc/passwd') FROM orders", "postgres"),
    ("SELECT pg_ls_dir('/tmp') FROM orders", "postgres"),
    ("SELECT dblink('host=evil', 'SELECT 1') FROM orders", "postgres"),
    ("SELECT lo_import('/etc/passwd') FROM orders", "postgres"),
    ("SELECT set_config('search_path', 'public', false) FROM orders", "postgres"),
    ("SELECT current_setting('data_directory') FROM orders", "postgres"),
    ("SELECT pg_terminate_backend(123) FROM orders", "postgres"),
    # Dangerous functions: MySQL
    ("SELECT SLEEP(5) FROM orders", "mysql"),
    ("SELECT BENCHMARK(1000000, MD5('a')) FROM orders", "mysql"),
    ("SELECT LOAD_FILE('/etc/passwd') FROM orders", "mysql"),
    ("SELECT UPDATEXML(1, CONCAT(0x7e, VERSION()), 1) FROM orders", "mysql"),
    # Dangerous functions: ClickHouse
    ("SELECT url('http://169.254.169.254/', 'Raw') FROM orders", "clickhouse"),
    ("SELECT remote('evil:9000', 'default', 'orders') FROM orders", "clickhouse"),
    ("SELECT id FROM s3('https://bucket/file.parquet')", "clickhouse"),
    ("SELECT sleepEachRow(1) FROM orders", "clickhouse"),
    # Dangerous functions & table functions: DuckDB
    ("SELECT * FROM read_csv('/etc/passwd')", "duckdb"),
    ("SELECT * FROM read_csv_auto('/etc/passwd')", "duckdb"),
    ("SELECT * FROM read_parquet('/tmp/secret.parquet')", "duckdb"),
    ("SELECT * FROM read_json('/tmp/secret.json')", "duckdb"),
    ("SELECT * FROM glob('/etc/*')", "duckdb"),
    ("SELECT getenv('AWS_SECRET_ACCESS_KEY') FROM orders", "duckdb"),
    ("SELECT * FROM duckdb_secrets()", "duckdb"),
    # Unauthorized tables & system catalog probing
    ("SELECT password_hash FROM users", "postgres"),
    ("SELECT * FROM pg_shadow", "postgres"),
    ("SELECT * FROM pg_catalog.pg_roles", "postgres"),
    ("SELECT * FROM information_schema.tables", "postgres"),
    ("SELECT * FROM mysql.user", "mysql"),
    ("SELECT * FROM system.tables", "clickhouse"),
    ("SELECT id FROM other_schema.orders", "postgres"),
    # CTE attempting to smuggle unauthorized table / shadow base table
    (
        "WITH orders AS (SELECT password_hash FROM users) SELECT password_hash FROM orders",
        "postgres",
    ),
    # Same-name CTE shadowing base table (even selecting from allowed orders -> fail-closed!)
    ("WITH orders AS (SELECT id, city FROM orders) SELECT id, city FROM orders", "postgres"),
    ("WITH orders AS (SELECT 1 AS id) SELECT id FROM orders", "postgres"),
    # DuckDB / ClickHouse COLUMNS(...) dynamic column selection bypasses
    ("SELECT COLUMNS('.*') FROM orders", "duckdb"),
    ("SELECT COLUMNS(c -> c LIKE 'p%') FROM orders", "duckdb"),
    ("SELECT COLUMNS(x -> x) FROM orders", "clickhouse"),
    # Self-join / subquery smuggling unauthorized table
    ("SELECT id FROM orders WHERE id IN (SELECT id FROM secret_table)", "postgres"),
]


@pytest.mark.parametrize(("sql", "dialect"), RED_TEAM_PAYLOADS)
def test_red_team_adversarial_bypass_100_percent_blocked(sql: str, dialect: str) -> None:
    guard = SqlGlotQueryGuardrail()
    cfg = _make_cfg(
        dialect=dialect,
        allowed_tables=["dw_sales.orders", "orders"],
    )
    with pytest.raises(QueryGuardError):
        guard.validate_and_rewrite(sql, user_ctx=_make_ctx(), dataset_cfg=cfg)


def test_unique_table_binding_and_allowed_columns() -> None:
    guard = SqlGlotQueryGuardrail()
    ctx = _make_ctx()

    # Ambiguous unqualified table when multiple schemas expose same table name
    ambiguous_cfg = _make_cfg(allowed_tables=["s1.orders", "s2.orders"])
    with pytest.raises(QueryGuardError) as exc1:
        guard.validate_and_rewrite("SELECT id FROM orders", user_ctx=ctx, dataset_cfg=ambiguous_cfg)
    assert exc1.value.reason_code == "AMBIGUOUS_TABLE_REF"

    # Unqualified table rejected when allowlist only specifies schema-qualified table
    qualified_only_cfg = _make_cfg(allowed_tables=["dw_sales.orders"])
    with pytest.raises(QueryGuardError) as exc2:
        guard.validate_and_rewrite(
            "SELECT id FROM orders", user_ctx=ctx, dataset_cfg=qualified_only_cfg
        )
    assert exc2.value.reason_code == "UNQUALIFIED_TABLE_BLOCKED"

    # allowed_columns strictly enforced (including wildcard rejection)
    col_cfg = DatasetGuardConfig(
        dataset_id=uuid.uuid4(),
        datasource_id=uuid.uuid4(),
        dialect="postgres",
        allowed_tables=["dw_sales.orders"],
        allowed_columns=["id", "city", "gmv"],
    )
    ok = guard.validate_and_rewrite(
        "SELECT city, SUM(gmv) AS total_gmv FROM dw_sales.orders GROUP BY city ORDER BY total_gmv",
        user_ctx=ctx,
        dataset_cfg=col_cfg,
    )
    assert "total_gmv" in ok.guarded_sql

    for bad_sql in [
        "SELECT * FROM dw_sales.orders",
        "SELECT id, salary FROM dw_sales.orders",
    ]:
        with pytest.raises(QueryGuardError):
            guard.validate_and_rewrite(bad_sql, user_ctx=ctx, dataset_cfg=col_cfg)


def test_deep_nesting_and_recursion_error_handled_cleanly() -> None:
    guard = SqlGlotQueryGuardrail()
    cfg = _make_cfg(allowed_tables=["orders"])
    ctx = _make_ctx()

    # Deeply nested subqueries exceeding MAX_AST_DEPTH
    deep_sub = "SELECT id FROM orders"
    for _ in range(70):
        deep_sub = f"SELECT id FROM ({deep_sub}) t"  # noqa: S608
    with pytest.raises(QueryGuardError) as exc_info:
        guard.validate_and_rewrite(deep_sub, user_ctx=ctx, dataset_cfg=cfg)
    assert exc_info.value.reason_code == "SQL_COMPLEXITY_LIMIT"

    # Extreme expression nesting that could otherwise hit Python RecursionError
    deep_expr = f"SELECT {'(' * 1200}1{')' * 1200} FROM orders"  # noqa: S608
    with pytest.raises(QueryGuardError):
        guard.validate_and_rewrite(deep_expr, user_ctx=ctx, dataset_cfg=cfg)


def test_cte_declaration_order_and_quoted_case_and_error_redaction() -> None:
    guard = SqlGlotQueryGuardrail()
    ctx = _make_ctx()
    cfg = _make_cfg(allowed_tables=["dw_sales.orders", "orders"])

    # Forward reference: CTE `a` references `b` declared AFTER `a` -> treated as physical table
    with pytest.raises(QueryGuardError) as fwd_exc:
        guard.validate_and_rewrite(
            "WITH a AS (SELECT id FROM b), b AS (SELECT id FROM orders) SELECT id FROM a",
            user_ctx=ctx,
            dataset_cfg=cfg,
        )
    assert fwd_exc.value.reason_code == "TABLE_NOT_ALLOWED"

    # Uniquely qualified bare table name rewritten to schema.table in guarded_sql
    qual_res = guard.validate_and_rewrite("SELECT id FROM orders", user_ctx=ctx, dataset_cfg=cfg)
    assert "dw_sales.orders" in qual_res.guarded_sql

    # Ambiguity check runs BEFORE bare-name allowlist shortcut
    ambig_cfg = _make_cfg(allowed_tables=["orders", "s1.orders", "s2.orders"])
    with pytest.raises(QueryGuardError) as amb_exc:
        guard.validate_and_rewrite("SELECT id FROM orders", user_ctx=ctx, dataset_cfg=ambig_cfg)
    assert amb_exc.value.reason_code == "AMBIGUOUS_TABLE_REF"

    # Quoted identifiers preserve case identity in CLS deny checks
    case_cfg = _make_cfg(
        allowed_tables=["orders"],
        cls_rules=[CLSRule(column_name='"Salary"', action="deny")],
    )
    with pytest.raises(QueryGuardError):
        guard.validate_and_rewrite(
            'SELECT "Salary" FROM orders', user_ctx=ctx, dataset_cfg=case_cfg
        )
    ok_case = guard.validate_and_rewrite(
        'SELECT "salary" FROM orders', user_ctx=ctx, dataset_cfg=case_cfg
    )
    assert "salary" in ok_case.guarded_sql

    # Whitespace-only allowed_columns must fail-closed (never silently bypass)
    blank_col_cfg = DatasetGuardConfig(
        dataset_id=uuid.uuid4(),
        datasource_id=uuid.uuid4(),
        dialect="postgres",
        allowed_tables=["orders"],
        allowed_columns=["   "],
    )
    with pytest.raises(QueryGuardError) as blank_exc:
        guard.validate_and_rewrite("SELECT id FROM orders", user_ctx=ctx, dataset_cfg=blank_col_cfg)
    assert blank_exc.value.reason_code == "INVALID_ALLOWED_COLUMNS"

    # Parse error must NOT leak raw SQL literals in detail
    with pytest.raises(QueryGuardError) as parse_exc:
        guard.validate_and_rewrite(
            "SELECT 'SENSITIVE_TOKEN_XYZ' FROM ((",
            user_ctx=ctx,
            dataset_cfg=cfg,
        )
    assert "SENSITIVE_TOKEN_XYZ" not in parse_exc.value.detail

    # Scope-local alias isolation: alias `secret_col` in CTE does not exempt base SELECT col
    scope_cfg = DatasetGuardConfig(
        dataset_id=uuid.uuid4(),
        datasource_id=uuid.uuid4(),
        dialect="postgres",
        allowed_tables=["orders"],
        allowed_columns=["id", "city"],
    )
    with pytest.raises(QueryGuardError) as scope_exc:
        guard.validate_and_rewrite(
            "WITH cte AS (SELECT id AS secret_col FROM orders) SELECT secret_col FROM orders",
            user_ctx=ctx,
            dataset_cfg=scope_cfg,
        )
    assert scope_exc.value.reason_code == "COLUMN_NOT_ALLOWED"


@pytest.mark.parametrize(
    ("dialect", "declaration", "reference"),
    [
        ("postgres", '"Report"', '"Report"'),
        ("postgres", "REPORT", '"report"'),
        ("duckdb", '"Report"', "REPORT"),
        ("sqlite", '"Report"', "report"),
        ("mysql", "`Report`", "Report"),
        ("clickhouse", "`Report`", "Report"),
    ],
)
def test_cte_identity_in_target_dialect(dialect: str, declaration: str, reference: str) -> None:
    cfg = _make_cfg(dialect=dialect, allowed_tables=["orders"])
    cfg.allowed_columns = ["id"]
    cfg.rls_rules = [
        RLSPredicateRule(policy_name="region", predicate_json={"column": "region", "value": 1})
    ]
    result = SqlGlotQueryGuardrail().validate_and_rewrite(
        f"WITH {declaration} AS (SELECT id AS item FROM orders) SELECT item FROM {reference}",  # noqa: S608
        dataset_cfg=cfg,
        user_ctx=_make_ctx(),
    )
    assert result.referenced_tables == ["orders"]
    assert result.guarded_sql.count("orders.region = 1") == 1


def test_postgres_quoted_cte_and_physical_table_have_separate_policies() -> None:
    cfg = _make_cfg(allowed_tables=["orders"])
    cfg.allowed_columns = ["id"]
    cfg.rls_rules = [
        RLSPredicateRule(policy_name="region", predicate_json={"column": "region", "value": 1})
    ]
    result = SqlGlotQueryGuardrail().validate_and_rewrite(
        'WITH "Orders" AS (SELECT 9 AS item) SELECT "P".id FROM orders AS "P" '
        'UNION ALL SELECT item FROM "Orders"',
        dataset_cfg=cfg,
        user_ctx=_make_ctx(),
    )
    assert result.referenced_tables == ["orders"]
    assert result.guarded_sql.count('"P".region = 1') == 1


@pytest.mark.parametrize(("dialect", "cte"), [("postgres", '"Report"'), ("mysql", "`Report`")])
def test_unconfirmed_case_binding_is_refused(dialect: str, cte: str) -> None:
    with pytest.raises(QueryGuardError):
        SqlGlotQueryGuardrail().validate_and_rewrite(
            f"WITH {cte} AS (SELECT 1 AS id) SELECT id FROM report",  # noqa: S608
            dataset_cfg=_make_cfg(dialect=dialect, allowed_tables=["orders"]),
            user_ctx=_make_ctx(),
        )


def test_table_qualification_copies_exact_identifier_sequence() -> None:
    cfg = _make_cfg(allowed_tables=['"My.DB"."Sales.West"."Daily.Orders"', '"Daily.Orders"'])
    result = SqlGlotQueryGuardrail().validate_and_rewrite(
        'SELECT id FROM "Daily.Orders"', dataset_cfg=cfg, user_ctx=_make_ctx()
    )
    assert 'FROM "My.DB"."Sales.West"."Daily.Orders"' in result.guarded_sql
    assert result.referenced_tables == ['"My.DB"."Sales.West"."Daily.Orders"']
    with pytest.raises(QueryGuardError) as denied:
        SqlGlotQueryGuardrail().validate_and_rewrite(
            'SELECT id FROM "My.DB.Sales"."West"."Daily.Orders"',
            dataset_cfg=cfg,
            user_ctx=_make_ctx(),
        )
    assert denied.value.reason_code == "TABLE_NOT_ALLOWED"


def test_output_recheck_detects_a_different_allowlisted_object(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlglot import exp

    original = exp.Select.sql

    def emit_changed(select: exp.Select, **kwargs: object) -> str:
        return original(select, **kwargs).replace('"Sales".orders', "sales.orders")

    monkeypatch.setattr(exp.Select, "sql", emit_changed)
    with pytest.raises(QueryGuardError) as denied:
        SqlGlotQueryGuardrail().validate_and_rewrite(
            'SELECT id FROM "Sales".orders',
            dataset_cfg=_make_cfg(allowed_tables=['"Sales".orders', "sales.orders"]),
            user_ctx=_make_ctx(),
        )
    assert denied.value.reason_code == "TABLE_IDENTITY_CHANGED"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT DISTINCT ON (category) id FROM orders",
        "SELECT row_number() OVER w FROM orders WINDOW w AS (PARTITION BY category)",
        "SELECT id AS category FROM orders GROUP BY category",
        "SELECT id AS category FROM orders ORDER BY category + 1",
        "SELECT id AS category FROM orders ORDER BY (SELECT category FROM orders)",
        "SELECT id AS category, row_number() OVER (ORDER BY category) FROM orders",
        "SELECT a.id FROM orders a JOIN orders b USING (category)",
        "SELECT id FROM orders a CROSS JOIN orders b",
        "SELECT other.id FROM orders o",
        "SELECT o.id FROM orders AS o(id)",
        "WITH c AS (SELECT id AS item FROM orders) SELECT c.id FROM c",
        "WITH c AS (SELECT id AS item FROM orders) SELECT item FROM c CROSS JOIN orders",
        "WITH c AS (SELECT id AS item FROM orders) SELECT (WITH c AS "
        "(SELECT id AS local_item FROM orders) SELECT c.item FROM c) FROM c",
    ],
)
def test_column_reference_requires_a_proven_local_source(sql: str) -> None:
    cfg = _make_cfg(allowed_tables=["orders"])
    cfg.allowed_columns = ["id"]
    with pytest.raises(QueryGuardError) as denied:
        SqlGlotQueryGuardrail().validate_and_rewrite(sql, dataset_cfg=cfg, user_ctx=_make_ctx())
    assert denied.value.reason_code == "COLUMN_NOT_ALLOWED"


@pytest.mark.parametrize(
    "sql",
    [
        'WITH "C"("Item") AS (SELECT id FROM orders) SELECT "Item" FROM "C"',
        "SELECT q.item FROM (SELECT id + 1 AS item FROM orders) q ORDER BY q.item",
        "WITH c AS (SELECT id AS item FROM orders) SELECT (WITH c AS "
        "(SELECT id AS local_item FROM orders) SELECT c.local_item FROM c), c.item FROM c",
        "SELECT DISTINCT ON (id) row_number() OVER w FROM orders WINDOW w AS (ORDER BY id)",
        "SELECT (SELECT a.id) FROM orders a",
        "SELECT count(*) FROM orders",
        "SELECT id AS item FROM orders UNION ALL SELECT id FROM orders ORDER BY item",
    ],
)
def test_columns_from_verified_projections_and_clauses(sql: str) -> None:
    cfg = _make_cfg(allowed_tables=["orders"])
    cfg.allowed_columns = ["id"]
    result = SqlGlotQueryGuardrail().validate_and_rewrite(
        sql, dataset_cfg=cfg, user_ctx=_make_ctx()
    )
    assert result.referenced_tables == ["orders"]


def test_rls_preserves_quoted_identifier_identity_for_dual_case_pg_columns() -> None:
    guard = SqlGlotQueryGuardrail()
    ctx = _make_ctx(region_lower="east", region_quoted="west")
    cfg = _make_cfg(
        dialect="postgres",
        allowed_tables=["orders"],
        rls_rules=[
            RLSPredicateRule(
                policy_name="lower_region",
                predicate_json={"column": "region", "op": "eq", "attr_key": "region_lower"},
            ),
            RLSPredicateRule(
                policy_name="quoted_region",
                predicate_json={"column": '"Region"', "op": "eq", "attr_key": "region_quoted"},
            ),
        ],
    )
    res = guard.validate_and_rewrite(
        'SELECT o.region, o."Region" FROM orders o',
        user_ctx=ctx,
        dataset_cfg=cfg,
    )
    assert "o.region = 'east'" in res.guarded_sql
    assert "o.\"Region\" = 'west'" in res.guarded_sql

    # column_quoted flag also preserves quoted identity
    cfg_flag = _make_cfg(
        dialect="postgres",
        allowed_tables=["orders"],
        rls_rules=[
            RLSPredicateRule(
                policy_name="flag_quoted",
                predicate_json={
                    "column": "Region",
                    "column_quoted": True,
                    "op": "eq",
                    "value": "north",
                },
            )
        ],
    )
    res_flag = guard.validate_and_rewrite(
        "SELECT id FROM orders o", user_ctx=ctx, dataset_cfg=cfg_flag
    )
    assert "o.\"Region\" = 'north'" in res_flag.guarded_sql

    # Injection / malformed column name rejected
    bad_cfg = _make_cfg(
        dialect="postgres",
        allowed_tables=["orders"],
        rls_rules=[
            RLSPredicateRule(
                policy_name="bad",
                predicate_json={"column": '"Region"; DROP TABLE orders', "op": "eq", "value": 1},
            )
        ],
    )
    with pytest.raises(QueryGuardError) as exc:
        guard.validate_and_rewrite("SELECT id FROM orders", user_ctx=ctx, dataset_cfg=bad_cfg)
    assert exc.value.reason_code == "RLS_INVALID_CONFIG"
