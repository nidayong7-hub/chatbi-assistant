"""Unified table catalog sync and explicit manual description import.

Indexes both active modeled datasets and unmodeled physical tables via DataSourceConnector SPI.
- Never auto-creates semantic datasets/metrics/dimensions/rules/golden_sqls for unmodeled tables.
- Strictly excludes inactive semantic datasets (e.g. disabled wide views) so they never re-appear
  as unmodeled physical tables.
- Never auto-guesses mappings from external ontology JSON files.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequestError
from app.db.base import utc_now
from app.db.models.datasources import DataSource
from app.db.models.semantic import Dataset, Domain, TableCatalogEntry
from app.modules.access.engine import restricted_columns_by_dataset
from app.modules.datasources.connectors.base import (
    DataSourceConnector,
    TableMeta,
    mark_ambiguous_names,
)
from app.modules.query_guard.rules import BLOCKED_SYSTEM_SCHEMAS
from app.modules.semantic.embeddings.indexer import (
    invalidate_entity_embeddings,
    mark_entity_stale,
)

ConnectorResolver = Callable[[DataSource], DataSourceConnector]

_PII_ROLES: frozenset[str] = frozenset({"pii", "secret", "credential", "sensitive"})


def _normalize_schema(schema_name: str | None) -> str:
    return (schema_name or "").strip().strip('"`')


def _compute_sync_hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(raw).hexdigest()


def _read_no_egress_meta(entry: TableCatalogEntry | None) -> dict[str, bool] | None:
    if entry is None:
        return None
    for item in entry.column_comments_json or []:
        if isinstance(item, dict) and "_manual_no_egress" in item:
            return {
                "manual": bool(item.get("_manual_no_egress")),
                "inherited": bool(item.get("_inherited_no_egress")),
            }
    return None


def _resolve_no_egress(
    existing: TableCatalogEntry | None,
    *,
    inherited_no_egress: bool,
) -> tuple[bool, bool]:
    """Return (effective_no_egress, manual_no_egress), never dropping manual restrictions."""
    if existing is None:
        return inherited_no_egress, False
    meta = _read_no_egress_meta(existing)
    if meta is None:
        # Legacy entry without explicit provenance marker: fail closed on existing.no_egress.
        manual = bool(existing.no_egress)
    elif meta["manual"]:
        manual = True
    elif existing.no_egress and not meta["inherited"]:
        # Operator directly enabled existing.no_egress after the previous sync.
        manual = True
    else:
        manual = False
    return bool(inherited_no_egress or manual), manual


def _attach_no_egress_meta(
    col_comments: list[dict[str, Any]],
    *,
    manual_no_egress: bool,
    inherited_no_egress: bool,
) -> list[dict[str, Any]]:
    cleaned = [
        c
        for c in col_comments
        if not (isinstance(c, dict) and ("_manual_no_egress" in c or "_inherited_no_egress" in c))
    ]
    cleaned.append(
        {
            "name": "",
            "_manual_no_egress": bool(manual_no_egress),
            "_inherited_no_egress": bool(inherited_no_egress),
        }
    )
    return cleaned


def _build_sync_payload(
    *,
    domain_id: uuid.UUID | None,
    dataset_id: uuid.UUID | None,
    table_type: str,
    display_name: str,
    table_comment: str,
    column_comments: list[dict[str, Any]],
    business_description: str,
    aliases: list[str],
    sample_questions: list[str],
    is_modeled: bool,
    no_egress: bool,
    manual_no_egress: bool,
    inherited_no_egress: bool,
) -> dict[str, Any]:
    return {
        "domain_id": str(domain_id) if domain_id else None,
        "dataset_id": str(dataset_id) if dataset_id else None,
        "table_type": table_type,
        "display_name": display_name,
        "table_comment": table_comment,
        "column_comments": column_comments,
        "business_description": business_description,
        "aliases": aliases,
        "sample_questions": sample_questions,
        "is_modeled": is_modeled,
        "no_egress": bool(no_egress),
        "manual_no_egress": bool(manual_no_egress),
        "inherited_no_egress": bool(inherited_no_egress),
    }


def _sanitize_column_comments(
    *,
    physical_table: TableMeta | None,
    dataset: Dataset | None,
    restricted_cols: set[str],
    no_egress: bool,
) -> list[dict[str, Any]]:
    """Build sanitized column metadata respecting CLS/PII roles and no_egress policy."""
    inventory = (
        [{"name": "", "_physical_columns": [c.name.strip() for c in physical_table.columns]}]
        if dataset and physical_table and physical_table.columns
        else []
    )
    if no_egress:
        return inventory

    ds_col_map: dict[str, dict[str, Any]] = {}
    if dataset is not None:
        for col in dataset.columns_json or []:
            if not isinstance(col, dict):
                continue
            cname = str(col.get("name") or "").strip()
            if cname:
                ds_col_map[cname.casefold()] = col

    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    if physical_table is not None and physical_table.columns:
        for pcol in physical_table.columns:
            cname = pcol.name.strip()
            if not cname:
                continue
            ckey = cname.casefold()
            if ckey in restricted_cols or (dataset and ckey not in ds_col_map):
                continue
            ds_col = ds_col_map.get(ckey, {})
            role = str(ds_col.get("role") or "").strip().lower()
            if role in _PII_ROLES:
                continue
            comment = str(
                pcol.comment or ds_col.get("comment") or ds_col.get("description") or ""
            ).strip()
            result.append(
                {
                    "name": cname,
                    "type": pcol.data_type,
                    "comment": comment,
                }
            )
            seen.add(ckey)

    if dataset is not None:
        for col in dataset.columns_json or []:
            if not isinstance(col, dict):
                continue
            cname = str(col.get("name") or "").strip()
            if not cname:
                continue
            ckey = cname.casefold()
            if ckey in seen or ckey in restricted_cols:
                continue
            role = str(col.get("role") or "").strip().lower()
            if role in _PII_ROLES:
                continue
            comment = str(col.get("comment") or col.get("description") or "").strip()
            ctype = str(col.get("type") or col.get("data_type") or "").strip()
            result.append({"name": cname, "type": ctype, "comment": comment})
            seen.add(ckey)

    return result + inventory


@dataclass
class TableCatalogSyncReport:
    """Safe summary of a manual table catalog sync run."""

    dry_run: bool
    datasources_scanned: int = 0
    datasources_skipped: int = 0
    modeled_created: int = 0
    modeled_updated: int = 0
    modeled_unchanged: int = 0
    unmodeled_created: int = 0
    unmodeled_updated: int = 0
    unmodeled_unchanged: int = 0
    excluded_inactive_dataset: int = 0
    deactivated_missing: int = 0
    skipped_ambiguous_or_system: int = 0
    errors: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "datasources_scanned": self.datasources_scanned,
            "datasources_skipped": self.datasources_skipped,
            "modeled_created": self.modeled_created,
            "modeled_updated": self.modeled_updated,
            "modeled_unchanged": self.modeled_unchanged,
            "unmodeled_created": self.unmodeled_created,
            "unmodeled_updated": self.unmodeled_updated,
            "unmodeled_unchanged": self.unmodeled_unchanged,
            "excluded_inactive_dataset": self.excluded_inactive_dataset,
            "deactivated_missing": self.deactivated_missing,
            "skipped_ambiguous_or_system": self.skipped_ambiguous_or_system,
            "errors": self.errors,
        }


def _match_dataset_for_table(
    table: TableMeta,
    *,
    by_qualified: dict[tuple[str, str], Dataset],
    by_bare: dict[str, list[Dataset]],
) -> Dataset | None:
    schema_key = _normalize_schema(table.schema_name).casefold()
    name_key = table.table_name.strip().casefold()
    hit = by_qualified.get((schema_key, name_key))
    if hit is not None:
        return hit
    bare_hits = by_bare.get(name_key) or []
    # Match schema-less legacy registrations (or unique bare match) so inactive wide views
    # are strictly protected regardless of schema qualification.
    for ds in bare_hits:
        ds_schema = _normalize_schema(ds.source_schema).casefold()
        if not ds_schema or ds_schema == schema_key:
            return ds
    return None


async def sync_table_catalog(
    session: AsyncSession,
    *,
    connector_resolver: ConnectorResolver,
    tenant_id: uuid.UUID | None = None,
    datasource_id: uuid.UUID | None = None,
    dry_run: bool = False,
    deactivate_missing: bool = True,
) -> TableCatalogSyncReport:
    """Sync physical tables + comments and active modeled datasets into table_catalog_entries."""
    report = TableCatalogSyncReport(dry_run=dry_run)

    ds_stmt = select(DataSource)
    if tenant_id is not None:
        ds_stmt = ds_stmt.where(DataSource.tenant_id == tenant_id)
    if datasource_id is not None:
        ds_stmt = ds_stmt.where(DataSource.id == datasource_id)
    sources = list((await session.execute(ds_stmt)).scalars().all())
    if datasource_id is not None and not sources:
        raise BadRequestError("未找到指定数据源。", code="DATASOURCE_NOT_FOUND")

    dom_stmt = select(Domain)
    if tenant_id is not None:
        dom_stmt = dom_stmt.where(Domain.tenant_id == tenant_id)
    domains = {d.id: d for d in (await session.execute(dom_stmt)).scalars().all()}
    restricted_by_ds = await restricted_columns_by_dataset(session, tenant_id=tenant_id)

    now = utc_now()

    for source in sources:
        if (
            not source.is_active
            or source.last_test_status != "ok_readonly"
            or source.engine_type.lower() == "duckdb"
        ):
            report.datasources_skipped += 1
            continue

        report.datasources_scanned += 1
        src_meta = source.connection_meta_json or {}
        src_no_egress = bool(src_meta.get("no_egress"))

        datasets_for_src = list(
            (
                await session.execute(
                    select(Dataset).where(
                        Dataset.tenant_id == source.tenant_id,
                        Dataset.datasource_id == source.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        by_qualified: dict[tuple[str, str], Dataset] = {}
        by_bare: dict[str, list[Dataset]] = {}
        domain_ids_for_src: set[uuid.UUID] = set()
        for d in datasets_for_src:
            domain_ids_for_src.add(d.domain_id)
            sc = _normalize_schema(d.source_schema).casefold()
            tb = d.source_table.strip().casefold()
            by_qualified[(sc, tb)] = d
            by_bare.setdefault(tb, []).append(d)

        # Infer domain for unmodeled physical tables only when datasource maps unambiguously
        # to a single domain.
        inferred_domain_id = (
            next(iter(domain_ids_for_src)) if len(domain_ids_for_src) == 1 else None
        )
        inferred_domain = domains.get(inferred_domain_id) if inferred_domain_id else None

        existing_entries = {
            (_normalize_schema(e.schema_name).casefold(), e.table_name.strip().casefold()): e
            for e in (
                await session.execute(
                    select(TableCatalogEntry).where(
                        TableCatalogEntry.tenant_id == source.tenant_id,
                        TableCatalogEntry.datasource_id == source.id,
                    )
                )
            )
            .scalars()
            .all()
        }

        try:
            connector = connector_resolver(source)
            catalog = await connector.list_tables(include_columns=True)
        except Exception as exc:
            report.errors.append(
                {
                    "datasource_id": str(source.id),
                    "datasource_name": source.name,
                    "error": f"{type(exc).__name__}: failed to list tables",
                }
            )
            continue

        mark_ambiguous_names(catalog, ((t.schema_name, t.table_name) for t in catalog))
        seen_keys: set[tuple[str, str]] = set()
        handled_dataset_ids: set[uuid.UUID] = set()

        for table in catalog:
            schema_raw = _normalize_schema(table.schema_name)
            schema_key = schema_raw.casefold()
            table_raw = table.table_name.strip()
            table_key = table_raw.casefold()
            if (
                not table_raw
                or schema_key in BLOCKED_SYSTEM_SCHEMAS
                or table.ambiguous_qualified_name
            ):
                report.skipped_ambiguous_or_system += 1
                continue

            entry_key = (schema_key, table_key)
            matched_ds = _match_dataset_for_table(table, by_qualified=by_qualified, by_bare=by_bare)
            existing = existing_entries.get(entry_key)

            # Never expose inactive semantic datasets (or datasets in inactive domains) as
            # unmodeled physical tables!
            if matched_ds is not None:
                handled_dataset_ids.add(matched_ds.id)
                dom_obj = domains.get(matched_ds.domain_id)
                if not matched_ds.is_active or (dom_obj is not None and not dom_obj.is_active):
                    report.excluded_inactive_dataset += 1
                    seen_keys.add(entry_key)
                    if existing is not None and existing.is_active:
                        report.deactivated_missing += 1
                        if not dry_run:
                            existing.is_active = False
                            existing.is_modeled = True
                            existing.dataset_id = matched_ds.id
                            existing.last_synced_at = now
                            await invalidate_entity_embeddings(
                                session,
                                entity_type="table_catalog",
                                entity_id=existing.id,
                                tenant_id=source.tenant_id,
                            )
                    continue

                is_modeled = True
                dataset_id_val: uuid.UUID | None = matched_ds.id
                domain_id_val: uuid.UUID | None = matched_ds.domain_id
                display_name = matched_ds.name
                restricted = restricted_by_ds.get(matched_ds.id, set())
                inherited_no_egress = bool(
                    src_no_egress
                    or matched_ds.no_egress
                    or (dom_obj.no_egress if dom_obj is not None else False)
                )
                no_egress, manual_no_egress = _resolve_no_egress(
                    existing, inherited_no_egress=inherited_no_egress
                )
            else:
                is_modeled = False
                dataset_id_val = None
                domain_id_val = inferred_domain_id
                restricted = set()
                inherited_no_egress = bool(
                    src_no_egress
                    or (inferred_domain.no_egress if inferred_domain is not None else False)
                )
                no_egress, manual_no_egress = _resolve_no_egress(
                    existing, inherited_no_egress=inherited_no_egress
                )
                display_name = (
                    table_raw if no_egress else ((table.comment or "").strip() or table_raw)
                )

            seen_keys.add(entry_key)
            table_comment = "" if no_egress else (table.comment or "").strip()
            col_comments = _attach_no_egress_meta(
                _sanitize_column_comments(
                    physical_table=table,
                    dataset=matched_ds if is_modeled else None,
                    restricted_cols=restricted,
                    no_egress=no_egress,
                ),
                manual_no_egress=manual_no_egress,
                inherited_no_egress=inherited_no_egress,
            )

            # Preserve manual descriptions/aliases/sample_questions across re-syncs
            manual_desc = existing.business_description if existing is not None else ""
            manual_aliases = list(existing.aliases_json or []) if existing is not None else []
            manual_samples = (
                list(existing.sample_questions_json or []) if existing is not None else []
            )
            sync_hash = _compute_sync_hash(
                _build_sync_payload(
                    domain_id=domain_id_val,
                    dataset_id=dataset_id_val,
                    table_type=table.table_type,
                    display_name=display_name,
                    table_comment=table_comment,
                    column_comments=col_comments,
                    business_description=manual_desc,
                    aliases=manual_aliases,
                    sample_questions=manual_samples,
                    is_modeled=is_modeled,
                    no_egress=no_egress,
                    manual_no_egress=manual_no_egress,
                    inherited_no_egress=inherited_no_egress,
                )
            )

            if existing is None:
                if is_modeled:
                    report.modeled_created += 1
                else:
                    report.unmodeled_created += 1
                if not dry_run:
                    session.add(
                        TableCatalogEntry(
                            tenant_id=source.tenant_id,
                            datasource_id=source.id,
                            domain_id=domain_id_val,
                            dataset_id=dataset_id_val,
                            schema_name=schema_raw,
                            table_name=table_raw,
                            table_type=table.table_type,
                            display_name=display_name[:200],
                            table_comment=table_comment,
                            column_comments_json=col_comments,
                            business_description="",
                            aliases_json=[],
                            sample_questions_json=[],
                            is_modeled=is_modeled,
                            is_active=True,
                            no_egress=no_egress,
                            sync_hash=sync_hash,
                            last_synced_at=now,
                        )
                    )
            elif (
                existing.sync_hash == sync_hash
                and existing.is_active
                and existing.is_modeled == is_modeled
            ):
                if is_modeled:
                    report.modeled_unchanged += 1
                else:
                    report.unmodeled_unchanged += 1
            else:
                if is_modeled:
                    report.modeled_updated += 1
                else:
                    report.unmodeled_updated += 1
                if not dry_run:
                    existing.domain_id = domain_id_val
                    existing.dataset_id = dataset_id_val
                    existing.table_type = table.table_type
                    existing.display_name = display_name[:200]
                    existing.table_comment = table_comment
                    existing.column_comments_json = col_comments
                    existing.is_modeled = is_modeled
                    existing.is_active = True
                    existing.no_egress = no_egress
                    existing.sync_hash = sync_hash
                    existing.last_synced_at = now
                    if no_egress:
                        await invalidate_entity_embeddings(
                            session,
                            entity_type="table_catalog",
                            entity_id=existing.id,
                            tenant_id=source.tenant_id,
                        )
                    else:
                        await mark_entity_stale(
                            session,
                            entity_type="table_catalog",
                            entity_id=existing.id,
                            tenant_id=source.tenant_id,
                        )

        # Ensure active modeled datasets backed by base_sql (virtual view) stay cataloged
        for ds in datasets_for_src:
            if ds.id in handled_dataset_ids:
                continue
            dom_obj = domains.get(ds.domain_id)
            if not ds.is_active or (dom_obj is not None and not dom_obj.is_active):
                report.excluded_inactive_dataset += 1
                continue
            if not (ds.base_sql and ds.base_sql.strip()):
                continue
            schema_raw = _normalize_schema(ds.source_schema)
            table_raw = ds.source_table.strip()
            entry_key = (schema_raw.casefold(), table_raw.casefold())
            seen_keys.add(entry_key)
            existing = existing_entries.get(entry_key)
            inherited_no_egress = bool(
                src_no_egress
                or ds.no_egress
                or (dom_obj.no_egress if dom_obj is not None else False)
            )
            no_egress, manual_no_egress = _resolve_no_egress(
                existing, inherited_no_egress=inherited_no_egress
            )
            col_comments = _attach_no_egress_meta(
                _sanitize_column_comments(
                    physical_table=None,
                    dataset=ds,
                    restricted_cols=restricted_by_ds.get(ds.id, set()),
                    no_egress=no_egress,
                ),
                manual_no_egress=manual_no_egress,
                inherited_no_egress=inherited_no_egress,
            )
            manual_desc = existing.business_description if existing is not None else ""
            manual_aliases = list(existing.aliases_json or []) if existing is not None else []
            manual_samples = (
                list(existing.sample_questions_json or []) if existing is not None else []
            )
            sync_hash = _compute_sync_hash(
                _build_sync_payload(
                    domain_id=ds.domain_id,
                    dataset_id=ds.id,
                    table_type="view",
                    display_name=ds.name,
                    table_comment=ds.description if not no_egress else "",
                    column_comments=col_comments,
                    business_description=manual_desc,
                    aliases=manual_aliases,
                    sample_questions=manual_samples,
                    is_modeled=True,
                    no_egress=no_egress,
                    manual_no_egress=manual_no_egress,
                    inherited_no_egress=inherited_no_egress,
                )
            )
            if existing is None:
                report.modeled_created += 1
                if not dry_run:
                    session.add(
                        TableCatalogEntry(
                            tenant_id=source.tenant_id,
                            datasource_id=source.id,
                            domain_id=ds.domain_id,
                            dataset_id=ds.id,
                            schema_name=schema_raw,
                            table_name=table_raw,
                            table_type="view",
                            display_name=ds.name[:200],
                            table_comment=ds.description if not no_egress else "",
                            column_comments_json=col_comments,
                            business_description="",
                            aliases_json=[],
                            sample_questions_json=[],
                            is_modeled=True,
                            is_active=True,
                            no_egress=no_egress,
                            sync_hash=sync_hash,
                            last_synced_at=now,
                        )
                    )
            elif existing.sync_hash == sync_hash and existing.is_active and existing.is_modeled:
                report.modeled_unchanged += 1
            else:
                report.modeled_updated += 1
                if not dry_run:
                    existing.domain_id = ds.domain_id
                    existing.dataset_id = ds.id
                    existing.table_type = "view"
                    existing.display_name = ds.name[:200]
                    existing.table_comment = ds.description if not no_egress else ""
                    existing.column_comments_json = col_comments
                    existing.is_modeled = True
                    existing.is_active = True
                    existing.no_egress = no_egress
                    existing.sync_hash = sync_hash
                    existing.last_synced_at = now
                    if no_egress:
                        await invalidate_entity_embeddings(
                            session,
                            entity_type="table_catalog",
                            entity_id=existing.id,
                            tenant_id=source.tenant_id,
                        )
                    else:
                        await mark_entity_stale(
                            session,
                            entity_type="table_catalog",
                            entity_id=existing.id,
                            tenant_id=source.tenant_id,
                        )

        # Deactivate entries whose physical tables were deleted or dropped
        if deactivate_missing:
            for key, entry in existing_entries.items():
                if key not in seen_keys and entry.is_active:
                    report.deactivated_missing += 1
                    if not dry_run:
                        entry.is_active = False
                        entry.last_synced_at = now
                        await invalidate_entity_embeddings(
                            session,
                            entity_type="table_catalog",
                            entity_id=entry.id,
                            tenant_id=source.tenant_id,
                        )

    if not dry_run:
        await session.commit()
    return report


class TableCatalogDescriptionItem(BaseModel):
    """Explicit manual description entry tied to an exact physical table identity."""

    model_config = ConfigDict(extra="forbid")

    datasource_id: uuid.UUID
    schema_name: str = Field(default="", max_length=128)
    table_name: str = Field(min_length=1, max_length=255)
    display_name: str | None = Field(default=None, max_length=200)
    business_description: str | None = Field(default=None, max_length=4000)
    aliases: list[str] | None = Field(default=None, max_length=50)
    sample_questions: list[str] | None = Field(default=None, max_length=50)


class TableCatalogDescriptionImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["json", "yaml"] = "json"
    entries: list[TableCatalogDescriptionItem] | None = None
    content: str | None = Field(default=None, max_length=500_000)
    dry_run: bool = True


async def import_table_catalog_descriptions(
    session: AsyncSession,
    payload: TableCatalogDescriptionImportRequest,
    *,
    tenant_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Validate and apply manually confirmed table descriptions (never auto-guesses mappings)."""
    items: list[TableCatalogDescriptionItem] = []
    if payload.entries is not None:
        items.extend(payload.entries)
    elif payload.content is not None and payload.content.strip():
        try:
            raw_obj = (
                yaml.safe_load(payload.content)
                if payload.format == "yaml"
                else json.loads(payload.content)
            )
        except Exception as exc:
            raise BadRequestError(
                f"无法解析 {payload.format.upper()} 内容: {type(exc).__name__}",
                code="INVALID_IMPORT_CONTENT",
            ) from exc
        raw_list = raw_obj.get("entries") if isinstance(raw_obj, dict) else raw_obj
        if not isinstance(raw_list, list):
            raise BadRequestError(
                "导入载荷须为条目数组或包含 entries 数组的对象。",
                code="INVALID_IMPORT_CONTENT",
            )
        try:
            items = [TableCatalogDescriptionItem.model_validate(x) for x in raw_list]
        except ValidationError as exc:
            raise BadRequestError(
                f"描述导入条目校验失败 ({len(exc.errors())} 处错误)",
                code="INVALID_IMPORT_ENTRY",
            ) from exc
    else:
        raise BadRequestError("请提供 entries 或 content。", code="EMPTY_IMPORT")

    matched = 0
    updated = 0
    skipped = 0
    errors: list[dict[str, str]] = []
    preview: list[dict[str, Any]] = []

    for idx, item in enumerate(items):
        schema_norm = _normalize_schema(item.schema_name)
        table_norm = item.table_name.strip()
        cat_lookup = select(TableCatalogEntry).where(
            TableCatalogEntry.datasource_id == item.datasource_id,
            TableCatalogEntry.schema_name == schema_norm,
            TableCatalogEntry.table_name == table_norm,
        )
        if tenant_id is not None:
            cat_lookup = cat_lookup.where(TableCatalogEntry.tenant_id == tenant_id)
        row = (await session.execute(cat_lookup)).scalar_one_or_none()
        if row is None:
            errors.append(
                {
                    "index": str(idx),
                    "table": f"{schema_norm}.{table_norm}" if schema_norm else table_norm,
                    "error": "未找到对应的已同步表目录记录（不会自动创建或猜测映射）",
                }
            )
            continue

        matched += 1
        changes: list[str] = []
        new_display = row.display_name
        new_desc = row.business_description
        new_aliases = list(row.aliases_json or [])
        new_samples = list(row.sample_questions_json or [])

        if item.display_name is not None and item.display_name.strip() != row.display_name:
            new_display = item.display_name.strip()[:200]
            changes.append("display_name")
        if (
            item.business_description is not None
            and item.business_description.strip() != row.business_description
        ):
            new_desc = item.business_description.strip()
            changes.append("business_description")
        if item.aliases is not None:
            cleaned_aliases = [a.strip() for a in item.aliases if a and a.strip()][:50]
            if cleaned_aliases != new_aliases:
                new_aliases = cleaned_aliases
                changes.append("aliases")
        if item.sample_questions is not None:
            cleaned_samples = [q.strip() for q in item.sample_questions if q and q.strip()][:50]
            if cleaned_samples != new_samples:
                new_samples = cleaned_samples
                changes.append("sample_questions")

        if not changes:
            skipped += 1
            continue

        updated += 1
        preview.append(
            {
                "datasource_id": str(row.datasource_id),
                "schema_name": row.schema_name,
                "table_name": row.table_name,
                "is_modeled": row.is_modeled,
                "changed_fields": changes,
            }
        )
        if not payload.dry_run:
            row.display_name = new_display
            row.business_description = new_desc
            row.aliases_json = new_aliases
            row.sample_questions_json = new_samples
            row_meta = _read_no_egress_meta(row)
            row_manual = bool(row_meta["manual"]) if row_meta is not None else bool(row.no_egress)
            row_inherited = bool(row_meta["inherited"]) if row_meta is not None else False
            row.sync_hash = _compute_sync_hash(
                _build_sync_payload(
                    domain_id=row.domain_id,
                    dataset_id=row.dataset_id,
                    table_type=row.table_type,
                    display_name=row.display_name,
                    table_comment=row.table_comment,
                    column_comments=list(row.column_comments_json or []),
                    business_description=row.business_description,
                    aliases=row.aliases_json,
                    sample_questions=row.sample_questions_json,
                    is_modeled=row.is_modeled,
                    no_egress=row.no_egress,
                    manual_no_egress=row_manual,
                    inherited_no_egress=row_inherited,
                )
            )
            await mark_entity_stale(
                session,
                entity_type="table_catalog",
                entity_id=row.id,
                tenant_id=row.tenant_id,
            )

    if not payload.dry_run and updated > 0:
        await session.commit()

    return {
        "dry_run": payload.dry_run,
        "total": len(items),
        "matched": matched,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
        "items": preview,
    }


async def list_table_catalog_entries(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID | None = None,
    datasource_id: uuid.UUID | None = None,
    domain_id: uuid.UUID | None = None,
    is_modeled: bool | None = None,
    is_active: bool | None = None,
) -> list[TableCatalogEntry]:
    stmt = select(TableCatalogEntry)
    if tenant_id is not None:
        stmt = stmt.where(TableCatalogEntry.tenant_id == tenant_id)
    if datasource_id is not None:
        stmt = stmt.where(TableCatalogEntry.datasource_id == datasource_id)
    if domain_id is not None:
        stmt = stmt.where(TableCatalogEntry.domain_id == domain_id)
    if is_modeled is not None:
        stmt = stmt.where(TableCatalogEntry.is_modeled.is_(is_modeled))
    if is_active is not None:
        stmt = stmt.where(TableCatalogEntry.is_active.is_(is_active))
    stmt = stmt.order_by(
        TableCatalogEntry.is_modeled.desc(),
        TableCatalogEntry.schema_name.asc(),
        TableCatalogEntry.table_name.asc(),
    )
    return list((await session.execute(stmt)).scalars().all())
