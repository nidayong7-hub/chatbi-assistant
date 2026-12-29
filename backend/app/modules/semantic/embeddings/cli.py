"""Manual CLI for inspecting and syncing isolated semantic embedding indexes.

Usage:
  python -m app.modules.semantic.embeddings.cli status
  python -m app.modules.semantic.embeddings.cli sync --mode incremental --dry-run
  python -m app.modules.semantic.embeddings.cli sync --mode build
  python -m app.modules.semantic.embeddings.cli sync --mode rebuild --deactivate-others
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid

from sqlalchemy import select

from app.core.config import get_settings
from app.db.models.semantic import Domain
from app.db.models.tenant import DEFAULT_TENANT_ID, Tenant
from app.db.session import dispose_db, get_session_factory, init_db
from app.modules.datasources.repository import DatasourceRepository
from app.modules.datasources.service import DatasourceService
from app.modules.semantic.catalog import sync_table_catalog
from app.modules.semantic.embeddings.indexer import (
    SemanticEmbeddingIndexer,
    SyncMode,
    get_embedding_index_status,
)
from app.modules.semantic.embeddings.provider import resolve_embedding_provider


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    init_db(settings)
    try:
        async with get_session_factory()() as session:
            tenant_id = DEFAULT_TENANT_ID
            tenant_code = getattr(args, "tenant", None)
            if tenant_code:
                tenant = (
                    await session.execute(
                        select(Tenant).where(Tenant.code == tenant_code.strip().lower())
                    )
                ).scalar_one_or_none()
                if tenant is None:
                    print(json.dumps({"error": f"tenant '{tenant_code}' not found"}))
                    return 2
                tenant_id = tenant.id

            domain_id: uuid.UUID | None = None
            if getattr(args, "domain", None):
                dom = (
                    await session.execute(
                        select(Domain).where(
                            Domain.tenant_id == tenant_id,
                            Domain.code == args.domain,
                        )
                    )
                ).scalar_one_or_none()
                if dom is None:
                    print(json.dumps({"error": f"domain '{args.domain}' not found"}))
                    return 2
                domain_id = dom.id

            if args.command == "status":
                status_payload = await get_embedding_index_status(
                    session, settings, tenant_id=tenant_id, domain_id=domain_id
                )
                print(json.dumps(status_payload, ensure_ascii=False, indent=2))
                return 0

            if args.command == "sync-catalog":
                ds_id = uuid.UUID(args.datasource_id) if args.datasource_id else None
                ds_svc = DatasourceService(DatasourceRepository(session), settings)
                cat_report = await sync_table_catalog(
                    session,
                    connector_resolver=ds_svc.build_connector_for,
                    tenant_id=tenant_id,
                    datasource_id=ds_id,
                    dry_run=args.dry_run,
                    deactivate_missing=not args.no_deactivate_missing,
                )
                print(json.dumps(cat_report.to_dict(), ensure_ascii=False, indent=2))
                return 0 if not cat_report.errors else 1

            _profile, provider, err_code, err_reason = resolve_embedding_provider(settings)
            if provider is None:
                print(
                    json.dumps(
                        {
                            "status": "not_configured",
                            "error_code": err_code,
                            "error_reason": err_reason,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 1

            indexer = SemanticEmbeddingIndexer(session=session, provider=provider)
            mode: SyncMode = args.mode
            report = await indexer.sync(
                mode=mode,
                tenant_id=tenant_id,
                domain_id=domain_id,
                dry_run=args.dry_run,
                deactivate_other_profiles=args.deactivate_others,
            )
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
            return 0 if report.failed_count == 0 else 1
    finally:
        await dispose_db()


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage isolated semantic embedding indexes")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show embedding configuration & index readiness")
    p_status.add_argument("--tenant", type=str, default=None, help="Filter by tenant code")
    p_status.add_argument("--domain", type=str, default=None, help="Filter by domain code")

    p_sync = sub.add_parser("sync", help="Run initial build, incremental sync, or rebuild")
    p_sync.add_argument("--tenant", type=str, default=None, help="Limit to a single tenant code")
    p_sync.add_argument(
        "--mode",
        choices=["incremental", "build", "rebuild"],
        default="incremental",
    )
    p_sync.add_argument("--domain", type=str, default=None, help="Limit to a single domain code")
    p_sync.add_argument("--dry-run", action="store_true", help="Preview counts without calling API")
    p_sync.add_argument(
        "--deactivate-others",
        action="store_true",
        help="Mark other (model, version, dim) profiles inactive after rebuild",
    )

    p_cat = sub.add_parser(
        "sync-catalog",
        help="Sync modeled datasets and unmodeled physical tables into table_catalog_entries",
    )
    p_cat.add_argument("--tenant", type=str, default=None, help="Limit to a single tenant code")
    p_cat.add_argument("--datasource-id", type=str, default=None, help="Limit to one datasource")
    p_cat.add_argument("--dry-run", action="store_true", help="Preview sync counts without writing")
    p_cat.add_argument(
        "--no-deactivate-missing",
        action="store_true",
        help="Do not deactivate catalog entries missing from physical schema",
    )

    args = parser.parse_args()
    sys.exit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
