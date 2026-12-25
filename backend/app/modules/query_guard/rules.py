"""Security rules, dialect mappings, and dangerous function/schema blocklists."""

from __future__ import annotations

import re

MAX_SQL_LENGTH = 65_536
HARD_MAX_ROWS = 100_000
HARD_MAX_OFFSET = 100_000
MAX_AST_DEPTH = 64
MAX_AST_NODES = 10_000

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Canonical sqlglot dialect mapping
DIALECT_ALIASES: dict[str, str] = {
    "pg": "postgres",
    "postgresql": "postgres",
    "postgres": "postgres",
    "mysql": "mysql",
    "mariadb": "mysql",
    "clickhouse": "clickhouse",
    "ch": "clickhouse",
    "starrocks": "starrocks",
    "sr": "starrocks",
    "doris": "doris",
    "duckdb": "duckdb",
    "sqlite": "sqlite",
}


def normalize_dialect(dialect: str | None) -> str:
    """Normalize datasource engine / dialect string to a supported sqlglot dialect."""
    if not dialect:
        return "postgres"
    key = dialect.strip().lower()
    return DIALECT_ALIASES.get(key, key)


# System schemas blocked from user/LLM SQL unless explicitly listed in allowed_tables
BLOCKED_SYSTEM_SCHEMAS: frozenset[str] = frozenset(
    {
        "pg_catalog",
        "pg_toast",
        "information_schema",
        "mysql",
        "performance_schema",
        "sys",
        "system",
        "duckdb_temp",
    }
)

# Dangerous functions blocked across PostgreSQL, MySQL, ClickHouse, Doris/StarRocks, DuckDB
DANGEROUS_FUNCTIONS: frozenset[str] = frozenset(
    {
        # --- PostgreSQL ---
        "pg_sleep",
        "pg_sleep_for",
        "pg_sleep_until",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_ls_logdir",
        "pg_ls_waldir",
        "pg_ls_tmpdir",
        "pg_ls_archive_statusdir",
        "pg_stat_file",
        "pg_execute_server_program",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_advisory_lock",
        "pg_advisory_lock_shared",
        "pg_try_advisory_lock",
        "pg_advisory_xact_lock",
        "pg_switch_wal",
        "pg_create_restore_point",
        "pg_export_snapshot",
        "pg_backend_pid",
        "pg_conf_load_time",
        "pg_postmaster_start_time",
        "pg_relation_filepath",
        "dblink",
        "dblink_exec",
        "dblink_connect",
        "dblink_connect_u",
        "dblink_disconnect",
        "dblink_open",
        "dblink_fetch",
        "dblink_send_query",
        "lo_import",
        "lo_export",
        "lo_get",
        "lo_put",
        "lo_unlink",
        "lo_from_bytea",
        "lo_open",
        "lo_write",
        "lo_read",
        "query_to_xml",
        "query_to_xml_and_xmlschema",
        "table_to_xml",
        "schema_to_xml",
        "database_to_xml",
        "cursor_to_xml",
        "set_config",
        "current_setting",
        "copy_to",
        "copy_from",
        "inet_server_addr",
        "inet_server_port",
        # --- MySQL / MariaDB / Doris / StarRocks ---
        "sleep",
        "benchmark",
        "load_file",
        "sys_exec",
        "sys_eval",
        "sys_get",
        "sys_set",
        "updatexml",
        "extractvalue",
        "get_lock",
        "release_lock",
        "release_all_locks",
        "is_free_lock",
        "is_used_lock",
        "name_const",
        "master_pos_wait",
        "source_pos_wait",
        "gtid_subset",
        "wait_for_executed_gtid_set",
        "s3",
        "hdfs",
        "http",
        "files",
        "query_external",
        # --- ClickHouse ---
        "url",
        "remote",
        "remotesecure",
        "cluster",
        "clusterallreplicas",
        "file",
        "s3cluster",
        "hdfscluster",
        "gcs",
        "azureblobstorage",
        "mysql",
        "postgresql",
        "mongodb",
        "redis",
        "jdbc",
        "odbc",
        "sqlite",
        "executable",
        "executablepool",
        "input",
        "generaterandom",
        "sleepeachrow",
        "dictget",
        "dictgetstring",
        "dictgetint64",
        "dictgetfloat64",
        "dictgetorNull".lower(),
        "dictionary",
        "format",
        "meilisearch",
        "iceberg",
        "deltalake",
        "hudi",
        # --- DuckDB ---
        "read_csv",
        "read_csv_auto",
        "read_parquet",
        "read_json",
        "read_json_auto",
        "read_ndjson",
        "read_ndjson_auto",
        "read_text",
        "read_blob",
        "glob",
        "sniff_csv",
        "parquet_scan",
        "parquet_metadata",
        "parquet_schema",
        "parquet_kv_metadata",
        "parquet_file_metadata",
        "csv_scan",
        "sqlite_scan",
        "sqlite_attach",
        "postgres_scan",
        "postgres_attach",
        "mysql_scan",
        "mysql_attach",
        "http_get",
        "http_post",
        "install",
        "load",
        "pragma",
        "getenv",
        "system",
        "shell",
        "exec",
        "eval",
        "duckdb_secrets",
        "duckdb_settings",
        "duckdb_extensions",
        "duckdb_functions",
        "duckdb_databases",
        "duckdb_tables",
        "duckdb_columns",
        "duckdb_schemas",
        "duckdb_views",
        "duckdb_indexes",
        "duckdb_constraints",
        "duckdb_types",
        "duckdb_keywords",
        "duckdb_memory",
        "duckdb_temporary_files",
        "pragma_database_list",
        "pragma_table_info",
        "pragma_version",
        # --- SQLite / Generic ---
        "load_extension",
        "randomblob",
        "zeroblob",
        "sqlite_version",
        "fts3_tokenizer",
        "writefile",
        "readfile",
        "columns",
    }
)

# SQL keyword tokens forbidden inside optimizer hints (/*+ ... */)
HINT_FORBIDDEN_KEYWORDS_RE = re.compile(
    r"(?i)\b(set_var|drop|delete|insert|update|alter|create|grant|revoke|exec|outfile|dumpfile|sleep|benchmark)\b"
)

# MySQL conditional execution comment opener e.g. /*!50000 ... */ or /*! ... */
CONDITIONAL_COMMENT_RE = re.compile(r"/\*!")

# Control characters other than tab, LF, CR
CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Mapping from sqlglot expression class names (lowercase) to forbidden functions
DANGEROUS_AST_CLASSES: frozenset[str] = frozenset(
    {
        "readcsv",
        "readparquet",
        "readjson",
        "readndjson",
        "parquetsource",
        "glob",
        "command",
        "columns",
    }
)
