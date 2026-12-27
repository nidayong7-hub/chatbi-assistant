"""Idempotent PostgreSQL 16 loader for the dedicated `chatbi_case_situation_biz` database.

Safety invariants:
- Refuses to operate on `chatbi`, `chatbi_sales_biz`, `postgres`, `template0`, `template1`.
- Never drops or modifies any other database or role (e.g., never touches `chatbi_ro`).
- Uses a dedicated read-only role (`chatbi_case_ro`) with SELECT-only grants on public schema.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any

import asyncpg

from app.scripts.case_situation.constants import (
    DEFAULT_BIZ_DB,
    DEFAULT_RO_ROLE,
    FORBIDDEN_TARGET_DBS,
    SEED,
)
from app.scripts.case_situation.generator import generate_all
from app.scripts.case_situation.schema import (
    ANALYTICAL_VIEWS,
    COMMENTS_DDL,
    SCHEMA_DDL,
    TABLE_LOAD_ORDER,
)

_SAFE_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def _assert_safe_target_db(db_name: str) -> None:
    if db_name.lower() in FORBIDDEN_TARGET_DBS:
        raise RuntimeError(f"Refusing to run case_situation loader on protected DB '{db_name}'")
    if not _SAFE_IDENT_RE.match(db_name):
        raise RuntimeError(f"Invalid target database identifier: '{db_name}'")


def _assert_safe_role(role_name: str) -> None:
    if role_name.lower() in {"chatbi", "chatbi_ro", "postgres"}:
        raise RuntimeError(f"Refusing to alter protected role '{role_name}'")
    if not _SAFE_IDENT_RE.match(role_name):
        raise RuntimeError(f"Invalid role identifier: '{role_name}'")


async def ensure_database_and_ro_role(
    *,
    host: str,
    port: int,
    admin_user: str,
    admin_password: str,
    target_db: str = DEFAULT_BIZ_DB,
    ro_role: str = DEFAULT_RO_ROLE,
    ro_password: str,
) -> dict[str, Any]:
    """Create dedicated business DB and dedicated read-only role if absent (zero touch to others)."""
    _assert_safe_target_db(target_db)
    _assert_safe_role(ro_role)

    conn = await asyncpg.connect(
        host=host, port=port, user=admin_user, password=admin_password, database="postgres"
    )
    created_db = False
    created_role = False
    try:
        exists_db = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", target_db)
        if not exists_db:
            await conn.execute(f'CREATE DATABASE "{target_db}" OWNER "{admin_user}"')
            created_db = True

        exists_role = await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", ro_role)
        escaped_pw = ro_password.replace("'", "''")
        if not exists_role:
            await conn.execute(
                f'CREATE ROLE "{ro_role}" LOGIN PASSWORD \'{escaped_pw}\' '
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS"
            )
            created_role = True
        else:
            await conn.execute(
                f'ALTER ROLE "{ro_role}" LOGIN PASSWORD \'{escaped_pw}\' '
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS"
            )

        # Restrict CONNECT strictly: revoke public on target DB, grant only to admin & ro_role
        await conn.execute(f'REVOKE ALL ON DATABASE "{target_db}" FROM PUBLIC')
        await conn.execute(f'GRANT ALL ON DATABASE "{target_db}" TO "{admin_user}"')
        await conn.execute(f'GRANT CONNECT ON DATABASE "{target_db}" TO "{ro_role}"')
    finally:
        await conn.close()
    return {
        "target_db": target_db,
        "ro_role": ro_role,
        "created_db": created_db,
        "created_role": created_role,
    }


async def load_case_situation_db(
    *,
    host: str,
    port: int,
    admin_user: str,
    admin_password: str,
    target_db: str = DEFAULT_BIZ_DB,
    ro_role: str = DEFAULT_RO_ROLE,
    seed: int = SEED,
) -> dict[str, Any]:
    """Idempotently create schema, truncate & bulk-COPY all 44 tables, create views, grant RO."""
    _assert_safe_target_db(target_db)
    _assert_safe_role(ro_role)

    t0 = time.perf_counter()
    dataset = generate_all(seed=seed)
    gen_ms = int((time.perf_counter() - t0) * 1000)

    t1 = time.perf_counter()
    conn = await asyncpg.connect(
        host=host, port=port, user=admin_user, password=admin_password, database=target_db
    )
    row_counts: dict[str, int] = {}
    view_counts: dict[str, int] = {}
    try:
        async with conn.transaction():
            # Apply idempotent DDL (drops & recreates views cleanly, creates tables if missing)
            await conn.execute(SCHEMA_DDL)
            # Truncate all 44 tables in reverse FK order for 100% idempotent reload
            trunc_list = ", ".join(f'public."{t}"' for t in reversed(TABLE_LOAD_ORDER))
            await conn.execute(f"TRUNCATE TABLE {trunc_list} CASCADE")

            # Bulk COPY in FK-safe order
            for table_name in TABLE_LOAD_ORDER:
                cols = dataset.columns[table_name]
                data = dataset.rows[table_name]
                await conn.copy_records_to_table(
                    table_name,
                    schema_name="public",
                    columns=cols,
                    records=data,
                )
                row_counts[table_name] = len(data)

            # Chinese comments on tables, views, and columns
            await conn.execute(COMMENTS_DDL)

            # Strictly read-only privileges for ro_role
            await conn.execute(f'REVOKE ALL ON SCHEMA public FROM "{ro_role}"')
            await conn.execute('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
            await conn.execute(f'GRANT USAGE ON SCHEMA public TO "{ro_role}"')
            await conn.execute(
                f'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM "{ro_role}"'
            )
            await conn.execute(
                f'GRANT SELECT ON ALL TABLES IN SCHEMA public TO "{ro_role}"'
            )
            await conn.execute(
                f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO "{ro_role}"'
            )

        # Update planner stats (outside transaction for clean visibility)
        await conn.execute("ANALYZE")

        for v in ANALYTICAL_VIEWS:
            view_counts[v] = int(
                await conn.fetchval(f'SELECT COUNT(*) FROM public."{v}"')  # noqa: S608
            )
    finally:
        await conn.close()

    load_ms = int((time.perf_counter() - t1) * 1000)
    return {
        "seed": seed,
        "target_db": target_db,
        "ro_role": ro_role,
        "generate_ms": gen_ms,
        "load_ms": load_ms,
        "table_count": len(row_counts),
        "total_table_rows": sum(row_counts.values()),
        "table_counts": row_counts,
        "view_counts": view_counts,
    }


async def _cli_main() -> None:
    host = os.environ.get("PG_HOST", "127.0.0.1")
    port = int(os.environ.get("PG_PORT", "5432"))
    admin_user = os.environ["PG_ADMIN_USER"]
    admin_password = os.environ["PG_ADMIN_PASSWORD"]
    target_db = os.environ.get("CASE_BIZ_DB", DEFAULT_BIZ_DB)
    ro_role = os.environ.get("CASE_RO_ROLE", DEFAULT_RO_ROLE)
    ro_password = os.environ.get("CASE_RO_PASSWORD")
    seed = int(os.environ.get("CASE_SEED", str(SEED)))

    if ro_password:
        await ensure_database_and_ro_role(
            host=host,
            port=port,
            admin_user=admin_user,
            admin_password=admin_password,
            target_db=target_db,
            ro_role=ro_role,
            ro_password=ro_password,
        )
    summary = await load_case_situation_db(
        host=host,
        port=port,
        admin_user=admin_user,
        admin_password=admin_password,
        target_db=target_db,
        ro_role=ro_role,
        seed=seed,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(_cli_main())
