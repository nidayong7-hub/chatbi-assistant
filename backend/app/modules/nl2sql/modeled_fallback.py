"""Least-privilege schema context for catalog winners without a usable metric."""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.semantic import Dataset, TableCatalogEntry
from app.modules.access.engine import extract_column_names
from app.modules.catalog_policy import physical_inventory
from app.modules.nl2sql.context_builder import PlannerContext
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle
from app.modules.query_guard import UserSecurityContext


@dataclass
class ModeledSchema:
    allowed: list[str]
    restricted: set[str]
    other_tables: set[str]
    comment: str
    column_comments: dict[str, str]
    complete: bool = True

    def safe(self, text: str) -> bool:
        return not any(
            re.search(rf"(?<![a-z0-9_]){re.escape(name)}(?![a-z0-9_])", text.casefold())
            for name in self.restricted | self.other_tables
        )

    def prepare_context(self, ctx: PlannerContext) -> None:
        # Only attach physical comments to matched, positively authorized dataset columns.
        for col in ctx.columns:
            comment = col["comment"] or self.column_comments.get(col["name"], "")
            col["comment"] = comment if self.complete and self.safe(comment) else ""
        for item in ctx.excluded:
            if item.asset_type == "column":
                item.code = item.name = "[受限列]"


async def modeled_schema(
    session: AsyncSession,
    bundle: ResolvedDatasetBundle,
    user: UserSecurityContext,
    entry: TableCatalogEntry | None,
) -> ModeledSchema:
    """Intersect current schema and access decision. Missing fields are denied even to admins."""
    ds = bundle.dataset
    scope = (user.scopes or {}).get(ds.id, {})
    columns = scope.get("columns") or {}
    denied = {r.column_name.casefold() for r in bundle.cls_rules if r.action != "allow"}
    denied.update(c.casefold() for c in scope.get("unclassified_columns", []))
    for dim in bundle.dimensions:
        if dim.is_sensitive or dim.no_egress:
            deps = extract_column_names(dim.column_expr)
            if deps is None:
                columns = {}  # Unknown dependencies cannot be safely exposed.
            else:
                denied.update(deps)
    names = []
    for col in ds.columns_json or []:
        if not isinstance(col, dict) or not col.get("name"):
            continue
        name = str(col["name"])
        names.append(name)
        if columns.get(name) != "allow" or str(col.get("role", "")).casefold() in {
            "pii",
            "secret",
            "credential",
            "sensitive",
        }:
            denied.add(name.casefold())
    allowed = [name for name in names if name.casefold() not in denied]
    # Even physical drift not registered on the Dataset can occur in free-form metadata.
    physical, complete = physical_inventory(entry)
    denied.update(physical - {name.casefold() for name in allowed})
    allowed = [name for name in allowed if name.casefold() not in denied]
    comments = {
        str(c["name"]): str(c.get("comment") or "")
        for c in (entry.column_comments_json if entry else []) or []
        if isinstance(c, dict) and c.get("name") in allowed
    }
    # Rules and free-text comments can reference other tables. Keep their names local.
    refs = (
        select(Dataset.source_table)
        .where(Dataset.tenant_id == user.effective_tenant_id)
        .union(
            select(TableCatalogEntry.table_name).where(
                TableCatalogEntry.tenant_id == user.effective_tenant_id
            )
        )
    )
    other_tables = {name.casefold() for name in await session.scalars(refs) if name}
    other_tables.discard(ds.source_table.casefold())
    comment = (entry.table_comment if entry else "") or ds.description or ds.name
    schema = ModeledSchema(allowed, denied, other_tables, comment, comments, complete)
    if not complete or not schema.safe(comment):
        schema.comment = ""
    return schema
