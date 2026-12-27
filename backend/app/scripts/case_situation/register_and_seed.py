"""Register read-only PG16 datasource, import semantic layer, sync pg_trgm dims, verify SQL.

Safety rules:
- Never modifies `chatbi_sales_biz`, `chatbi_ro`, `sales`/`omni_retail` domains, or existing users.
- Encrypts read-only role credentials using server `CREDENTIALS_MASTER_KEY` (AES-256-GCM).
- Validates the datasource with live `PostgresConnector.test_connection()` -> `ok_readonly`.
- Validates every Golden SQL via `SqlGlotQueryGuardrail` and executes against the RO connection.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.base import utc_now
from app.db.models.auth import User
from app.db.models.datasources import DataSource
from app.db.models.semantic import Dimension, GoldenSQL
from app.db.session import dispose_db, get_session_factory, init_db
from app.modules.datasources.repository import DatasourceRepository
from app.modules.datasources.service import DatasourceService, encrypt_credentials
from app.modules.query_guard import DatasetGuardConfig, SqlGlotQueryGuardrail, UserSecurityContext
from app.modules.semantic.repository import SemanticRepository
from app.modules.semantic.sync import sync_values
from app.modules.semantic.yaml_io import import_yaml_bundle
from app.scripts.case_situation.constants import (
    DATASOURCE_NAME,
    DEFAULT_BIZ_DB,
    DEFAULT_RO_ROLE,
    DOMAIN_CODE,
)
from app.scripts.case_situation.semantic_yaml import CASE_SITUATION_YAML


async def register_readonly_datasource(
    session: AsyncSession,
    settings: Settings,
    *,
    host: str,
    port: int,
    database: str,
    ro_user: str,
    ro_password: str,
    owner_id: uuid.UUID | None = None,
) -> tuple[DataSource, dict[str, Any]]:
    """Idempotently register and live-verify the read-only PostgreSQL 16 datasource."""
    existing = (
        await session.execute(select(DataSource).where(DataSource.name == DATASOURCE_NAME))
    ).scalar_one_or_none()
    if existing is None:
        ds_id = uuid.uuid4()
        enc_creds, key_ver = encrypt_credentials(settings, ds_id, {"password": ro_password})
        meta_payload: dict[str, Any] = {
            "host": host,
            "port": port,
            "database": database,
            "schema": "public",
            "username": ro_user,
            "ssl": False,
            "ssl_mode": None,
            "ssl_ca": None,
            "default_table": "vw_case_situation_wide",
            "egress_dlp_level": "L2",
            "no_egress": False,
        }
        if owner_id is not None:
            meta_payload["owner_id"] = str(owner_id)
        ds = DataSource(
            id=ds_id,
            name=DATASOURCE_NAME,
            engine_type="postgresql",
            description=(
                "本机 chatbi-postgres 独立公安案件态势模拟业务库，严格只读账号 chatbi_case_ro，"
                "含 44 张本体表与 6 张预聚合分析宽表视图（近两年固定种子全虚构数据）。"
            ),
            connection_meta_json=meta_payload,
            credentials_encrypted=enc_creds,
            encryption_key_version=key_ver,
            is_read_only=True,
            is_active=True,
            allow_unmodeled_query=True,
            default_timeout_seconds=30,
            max_rows=10000,
            created_by=owner_id,
        )
        session.add(ds)
        await session.flush()
    else:
        ds = existing
        enc_creds, key_ver = encrypt_credentials(settings, ds.id, {"password": ro_password})
        meta = dict(ds.connection_meta_json or {})
        meta.update(
            {
                "host": host,
                "port": port,
                "database": database,
                "schema": "public",
                "username": ro_user,
                "ssl": False,
                "default_table": "vw_case_situation_wide",
                "egress_dlp_level": "L2",
                "no_egress": False,
            }
        )
        if owner_id is not None:
            meta["owner_id"] = str(owner_id)
        ds.connection_meta_json = meta
        ds.credentials_encrypted = enc_creds
        ds.encryption_key_version = key_ver
        ds.is_read_only = True
        ds.is_active = True
        ds.allow_unmodeled_query = True
        await session.flush()

    ds_service = DatasourceService(DatasourceRepository(session), settings)
    connector = ds_service.build_connector_for(ds)
    test_res = await connector.test_connection()
    if not test_res.ok or not test_res.is_read_only_verified:
        raise RuntimeError(
            f"Read-only verification failed for {DATASOURCE_NAME}: "
            f"ok={test_res.ok} ro={test_res.is_read_only_verified} err={test_res.error_message}"
        )
    meta = dict(ds.connection_meta_json or {})
    meta["server_version"] = test_res.server_version
    meta["last_latency_ms"] = test_res.latency_ms
    ds.connection_meta_json = meta
    ds.last_tested_at = utc_now()
    ds.last_test_status = "ok_readonly"
    await session.commit()

    return ds, {
        "datasource_id": str(ds.id),
        "name": ds.name,
        "database": database,
        "ro_user": ro_user,
        "status": ds.last_test_status,
        "latency_ms": test_res.latency_ms,
        "server_version": test_res.server_version,
    }


async def seed_and_verify_case_situation(
    session: AsyncSession,
    settings: Settings,
    *,
    host: str,
    port: int,
    database: str,
    ro_user: str,
    ro_password: str,
) -> dict[str, Any]:
    """Register datasource, import semantic YAML, sync open_entity dims, validate Golden SQLs."""
    admin_user = (
        await session.execute(select(User).where(User.username == "admin"))
    ).scalar_one_or_none()
    owner_id = admin_user.id if admin_user else None

    ds, ds_info = await register_readonly_datasource(
        session,
        settings,
        host=host,
        port=port,
        database=database,
        ro_user=ro_user,
        ro_password=ro_password,
        owner_id=owner_id,
    )

    repo = SemanticRepository(session)
    yaml_summary = await import_yaml_bundle(
        repo,
        CASE_SITUATION_YAML,
        owner_id=owner_id,
        default_datasource_id=ds.id,
        dry_run=False,
    )

    # Sync open_entity dimensions into pg_trgm index
    domain_id = yaml_summary.domain_id
    assert domain_id is not None
    datasets = await repo.list_datasets(domain_id=domain_id)
    ds_service = DatasourceService(DatasourceRepository(session), settings)
    connector = ds_service.build_connector_for(ds)
    admin_ctx = UserSecurityContext(
        user_id=owner_id or uuid.uuid4(),
        username=admin_user.username if admin_user else "admin",
        email=admin_user.email if admin_user else "admin@chatbi.local",
        roles=["admin"],
        allowed_domain_ids=[domain_id],
    )

    synced_dims: list[dict[str, Any]] = []
    for dset in datasets:
        dims = await repo.list_dimensions(dataset_id=dset.id)
        for dim in dims:
            if dim.value_mode == "open_entity" and dim.sync_source_table and dim.sync_source_column:
                res = await sync_values(session, dim.id, admin_ctx, ds_service.build_connector_for)
                synced_dims.append(
                    {
                        "dataset": dset.code,
                        "dimension": dim.code,
                        "status": res.sync_status,
                        "count": res.synced_value_count,
                    }
                )
    await session.commit()

    # Validate every Golden SQL through SqlGlotQueryGuardrail AND execute on live RO connector
    guardrail = SqlGlotQueryGuardrail()
    golden_results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for dset in datasets:
        goldens = list(
            (await session.execute(select(GoldenSQL).where(GoldenSQL.dataset_id == dset.id)))
            .scalars()
            .all()
        )
        table_ref = (
            f"{dset.source_schema}.{dset.source_table}" if dset.source_schema else dset.source_table
        )
        allowed_cols = [
            str(c["name"])
            for c in (dset.columns_json or [])
            if isinstance(c, dict) and c.get("name")
        ]
        guard_cfg = DatasetGuardConfig(
            dataset_id=dset.id,
            datasource_id=ds.id,
            dialect="postgres",
            single_table_only=True,
            allowed_tables=[table_ref],
            allowed_columns=allowed_cols,
            allow_track2_sql=True,
            max_rows=1000,
        )
        for g in goldens:
            try:
                guarded = guardrail.validate_and_rewrite(
                    g.sql_text,
                    user_ctx=admin_ctx,
                    dataset_cfg=guard_cfg,
                    source_dialect="postgres",
                )
                qres = await connector.execute_sync(
                    guarded.guarded_sql, timeout_seconds=20, max_rows=100
                )
                golden_results.append(
                    {
                        "code": g.code,
                        "dataset": dset.code,
                        "row_count": qres.row_count,
                        "duration_ms": qres.duration_ms,
                        "status": "ok",
                    }
                )
            except Exception as exc:
                entry = {
                    "code": g.code,
                    "dataset": dset.code,
                    "error": f"{type(exc).__name__}: {exc}",
                }
                failures.append(entry)
                golden_results.append({**entry, "status": "failed"})

    # Verify explorer list_tables picks up Chinese comments
    tables = await connector.list_tables()
    cn_table_comments = sum(1 for t in tables if t.comment)
    cn_view_count = sum(1 for t in tables if t.table_type == "view")

    # Dimension summary
    all_dims = (
        (
            await session.execute(
                select(Dimension).where(Dimension.dataset_id.in_([d.id for d in datasets]))
            )
        )
        .scalars()
        .all()
    )
    dim_modes: dict[str, int] = {}
    for dm in all_dims:
        dim_modes[dm.value_mode] = dim_modes.get(dm.value_mode, 0) + 1

    return {
        "datasource": ds_info,
        "domain_code": DOMAIN_CODE,
        "domain_id": str(domain_id),
        "yaml_summary": yaml_summary.model_dump(mode="json"),
        "synced_open_entity_dims": synced_dims,
        "dimension_modes": dim_modes,
        "explorer_objects": len(tables),
        "explorer_views": cn_view_count,
        "explorer_tables_with_cn_comment": cn_table_comments,
        "golden_sql_total": len(golden_results),
        "golden_sql_passed": sum(1 for r in golden_results if r["status"] == "ok"),
        "golden_sql_failed": failures,
        "golden_sql_results": golden_results,
    }


async def _cli_main() -> None:
    settings = get_settings()
    init_db(settings)
    host = os.environ.get("PG_HOST", "127.0.0.1")
    port = int(os.environ.get("PG_PORT", "5432"))
    database = os.environ.get("CASE_BIZ_DB", DEFAULT_BIZ_DB)
    ro_user = os.environ.get("CASE_RO_ROLE", DEFAULT_RO_ROLE)
    ro_password = os.environ.get("CASE_RO_PASSWORD") or secrets.token_urlsafe(24)

    try:
        async with get_session_factory()() as session:
            result = await seed_and_verify_case_situation(
                session,
                settings,
                host=host,
                port=port,
                database=database,
                ro_user=ro_user,
                ro_password=ro_password,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        await dispose_db()


if __name__ == "__main__":
    asyncio.run(_cli_main())
