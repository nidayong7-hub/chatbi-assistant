"""Physical catalog identity and positive column grants shared by recall and planning."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ForbiddenError
from app.db.models.semantic import Dataset, TableCatalogEntry
from app.modules.query_guard import UserSecurityContext


def column_grants(user: UserSecurityContext) -> dict[uuid.UUID, set[str]]:
    return {
        did: {
            name
            for name, level in scope.get("columns", {}).items()
            if level == "allow" and name not in scope.get("unclassified_columns", [])
        }
        for did, scope in (user.scopes or {}).items()
    }


def permitted_columns(ds: Dataset, grants: set[str]) -> set[str]:
    return {
        str(c["name"])
        for c in ds.columns_json or []
        if isinstance(c, dict)
        and c.get("name") in grants
        and str(c.get("role", "")).strip().casefold()
        not in {"pii", "secret", "credential", "sensitive"}
    }


def column_terms(columns: list[dict[str, Any]], allowed: set[str]) -> list[str]:
    return [
        text
        for col in columns
        if isinstance(col, dict) and col.get("name") in allowed
        for text in (str(col["name"]), str(col.get("comment") or col.get("description") or ""))
        if text
    ]


async def ambiguous_datasets(session: AsyncSession, tenant: uuid.UUID | None) -> set[uuid.UUID]:
    """Check all physical schemas before applying role, domain or dataset filters."""
    ce = TableCatalogEntry
    stmt = (
        select(Dataset.id)
        .join(
            ce,
            (ce.tenant_id == Dataset.tenant_id)
            & (ce.datasource_id == Dataset.datasource_id)
            & (ce.table_name == Dataset.source_table),
        )
        .where(ce.is_active.is_(True), func.trim(func.coalesce(Dataset.source_schema, "")) == "")
        .group_by(Dataset.id)
        .having(func.count(distinct(ce.schema_name)) > 1)
    )
    if tenant:
        stmt = stmt.where(Dataset.tenant_id == tenant)
    return set(await session.scalars(stmt))


def bound_to(entry: TableCatalogEntry, ds: Dataset) -> bool:
    return bool(
        entry.is_active
        and entry.is_modeled
        and entry.tenant_id == ds.tenant_id
        and entry.domain_id == ds.domain_id
        and entry.dataset_id == ds.id
        and entry.datasource_id == ds.datasource_id
        and entry.table_name == ds.source_table
        and (not (ds.source_schema or "").strip() or ds.source_schema == entry.schema_name)
    )


async def read_catalog_policy(session: AsyncSession, ds: Dataset) -> TableCatalogEntry | None:
    ce = TableCatalogEntry
    stmt = select(ce).where(
        ce.tenant_id == ds.tenant_id,
        ce.datasource_id == ds.datasource_id,
        ce.table_name == ds.source_table,
        ce.is_active.is_(True),
    )
    if (ds.source_schema or "").strip():
        stmt = stmt.where(ce.schema_name == ds.source_schema)
    entries = list(await session.scalars(stmt.execution_options(populate_existing=True)))
    if len(entries) > 1:
        raise ForbiddenError("数据集未明确指定物理模式，无法安全定位。", code="AMBIGUOUS_TABLE")
    return next((e for e in entries if bound_to(e, ds)), None)
