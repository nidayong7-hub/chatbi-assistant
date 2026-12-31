"""Physical catalog identity and positive column grants shared by recall and planning."""

from __future__ import annotations

import re
import uuid
from typing import Any

import sqlglot
from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlglot import exp

from app.core.errors import ForbiddenError
from app.db.models.semantic import Dataset, Metric, TableCatalogEntry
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


def physical_inventory(entry: TableCatalogEntry | None) -> tuple[set[str], bool]:
    """The private inventory travels in the existing JSON, never in the public projection."""
    if entry is None:
        return set(), True
    rows = entry.column_comments_json or []
    names = {str(c["name"]).casefold() for c in rows if isinstance(c, dict) and c.get("name")}
    for item in rows:
        if not isinstance(item, dict):
            continue
        inventory = item.get("_physical_columns")
        if (
            isinstance(inventory, list)
            and inventory
            and all(isinstance(n, str) and n.strip() for n in inventory)
        ):
            names.update(n.casefold() for n in inventory)
            return names, True
    return names, False


def field_names(ds: Dataset) -> set[str]:
    return {
        str(c["name"]).casefold()
        for c in ds.columns_json or []
        if isinstance(c, dict) and c.get("name")
    }


def authorized_names(ds: Dataset, denied: set[str]) -> set[str]:
    names = {str(c["name"]) for c in ds.columns_json or [] if isinstance(c, dict) and c.get("name")}
    return {n.casefold() for n in permitted_columns(ds, names)} - denied


def safe_text(text: str, denied: set[str], complete: bool = True) -> str:
    if not complete or not text:
        return ""
    lowered = text.casefold()
    return (
        ""
        if any(
            name and re.search(rf"(?<![a-z0-9_]){re.escape(name)}(?![a-z0-9_])", lowered)
            for name in denied
        )
        else text
    )


def valid_stars(node: exp.Expression) -> bool:
    return all(
        isinstance(star.parent, exp.Count)
        and star.parent.this is star
        and not any(star.args.values())
        for star in node.find_all(exp.Star)
    )


def metric_key(metric: Metric, allowed: set[str] | None) -> str | None:
    """Return a canonical calculation only when every dependency is authorized."""
    if metric.compute_mode == "python":
        deps = python_dependencies(metric)
        return "python:" + metric.code if deps and (allowed is None or deps <= allowed) else None
    try:
        parsed = sqlglot.parse(metric.expression_sql)
        if len(parsed) != 1 or parsed[0] is None:
            return None
        expr = parsed[0]
        while isinstance(expr, (exp.Alias, exp.Paren)):
            expr = expr.this
        if expr.find(
            exp.Table, exp.Query, exp.DDL, exp.DML, exp.Command, exp.Placeholder
        ) or not valid_stars(expr):
            return None
        if allowed is not None and any(
            c.table or c.name.casefold() not in allowed for c in expr.find_all(exp.Column)
        ):
            return None
        if any(n.comments for n in expr.walk()):
            return None
        return expr.sql(normalize=True, comments=False)
    except (sqlglot.errors.SqlglotError, ValueError, TypeError):
        return None


def usable_metric(metric: Metric, allowed: set[str] | None) -> bool:
    return bool(metric.is_active and metric.status == "certified" and metric_key(metric, allowed))


def python_dependencies(metric: Metric) -> set[str]:
    cfg = getattr(metric, "python_config", None)
    if not isinstance(cfg, dict):
        return set()
    deps: set[str] = set()
    for d in cfg.get("dependencies") or []:
        if isinstance(d, str) and d.strip():
            deps.add(d.strip().casefold())
    pre_agg = cfg.get("pre_aggregate")
    if isinstance(pre_agg, dict):
        for k in pre_agg:
            if isinstance(k, str) and k.strip():
                deps.add(k.strip().casefold())
    pre_filter = cfg.get("pre_filter")
    if isinstance(pre_filter, str) and pre_filter.strip():
        try:
            deps.update(
                c.name.casefold() for c in sqlglot.parse_one(pre_filter).find_all(exp.Column)
            )
        except sqlglot.errors.SqlglotError:
            return set()
    return deps
