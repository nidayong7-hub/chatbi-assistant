"""Resolve exactly one unmodeled physical table without sending the catalog to an LLM."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequestError, ForbiddenError, NotFoundError
from app.db.models.datasources import DataSource
from app.db.models.semantic import Dataset, Domain, TableCatalogEntry
from app.modules.datasources.connectors.base import (
    DataSourceConnector,
    TableMeta,
    mark_ambiguous_names,
)
from app.modules.datasources.service import can_access_datasource
from app.modules.nl2sql.contracts import ClarificationEvent, ClarificationOption
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle, ensure_datasource_ready
from app.modules.nl2sql.table_catalog_retrieval import business_label
from app.modules.query_guard import UserSecurityContext, normalize_dialect
from app.modules.query_guard.rules import BLOCKED_SYSTEM_SCHEMAS
from app.modules.semantic.retrieval import trigram_similarity


def _ref(table: TableMeta) -> str:
    return ".".join(part for part in (table.schema_name, table.table_name) if part)


def _chinese_overlapping_bigrams(text: str) -> list[str]:
    bigrams: list[str] = []
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        for i in range(len(run) - 1):
            bigrams.append(run[i : i + 2])
    return bigrams


def _score(question: str, table: TableMeta) -> float:
    q = question.casefold()
    name = table.table_name.casefold()
    if name in q:
        return 1.0
    comment = (table.comment or "").casefold()
    if comment and comment in q:
        return 0.9
    ascii_tokens = re.findall(r"[a-z0-9]+", name + " " + comment)
    cjk_bigrams = _chinese_overlapping_bigrams(name + " " + comment)
    tokens = list(dict.fromkeys([*ascii_tokens, *cjk_bigrams]))
    overlap = sum(1 for token in tokens if token in q) / max(len(tokens), 1)
    return max(0.8 * overlap, trigram_similarity(q, name), trigram_similarity(q, comment))


async def resolve_cold_start(
    session: AsyncSession,
    *,
    datasource_id: uuid.UUID | None,
    domain: Domain | None,
    user_ctx: UserSecurityContext,
    question: str,
    anchored_table: str | None,
    connector_resolver: Callable[[DataSource], DataSourceConnector],
    preferred_table_refs: set[str] | None = None,
) -> ResolvedDatasetBundle | ClarificationEvent:
    if not user_ctx.permits("chat:unmodeled_query"):
        raise ForbiddenError("当前角色不可查询未认证库表。", code="UNMODELED_QUERY_FORBIDDEN")
    tenant_id = user_ctx.effective_tenant_id
    if datasource_id:
        source = (
            await session.execute(
                select(DataSource).where(
                    DataSource.id == datasource_id, DataSource.tenant_id == tenant_id
                )
            )
        ).scalar_one_or_none()
    else:
        sources = await session.scalars(
            select(DataSource).where(
                DataSource.tenant_id == tenant_id,
                DataSource.is_active.is_(True),
                DataSource.last_test_status == "ok_readonly",
                DataSource.allow_unmodeled_query.is_(True),
            )
        )
        eligible = [
            s
            for s in sources
            if s.engine_type.lower() != "duckdb" and can_access_datasource(s, user_ctx)
        ]
        # Narrow automatically by session domain's associated datasources when unspecified
        if domain is not None and len(eligible) > 1:
            active_domain_ds_ids = set(
                await session.scalars(
                    select(Dataset.datasource_id).where(
                        Dataset.domain_id == domain.id,
                        Dataset.is_active.is_(True),
                    )
                )
            )
            all_domain_ds_ids = active_domain_ds_ids or set(
                await session.scalars(
                    select(Dataset.datasource_id).where(Dataset.domain_id == domain.id)
                )
            )
            if all_domain_ds_ids:
                eligible = [s for s in eligible if s.id in all_domain_ds_ids]
        if len(eligible) > 1:
            raise BadRequestError("请指定要查询的数据源。", code="DATASOURCE_REQUIRED")
        source = eligible[0] if eligible else None
    if not source or not can_access_datasource(source, user_ctx):
        raise NotFoundError("未找到可查询的数据源。", code="DATASOURCE_NOT_FOUND")
    if not source.allow_unmodeled_query or source.engine_type.lower() == "duckdb":
        raise ForbiddenError("该数据源未开放无语义层问数。", code="UNMODELED_QUERY_DISABLED")
    ensure_datasource_ready(source)
    if not source.is_read_only:
        raise ForbiddenError("数据源必须只读。", code="DATASOURCE_NOT_VERIFIED")
    meta = source.connection_meta_json or {}
    if meta.get("no_egress") or (domain and domain.no_egress):
        raise ForbiddenError("防出网策略禁止裸库 SQL 生成。", code="UNMODELED_EGRESS_BLOCKED")

    # RLS and CLS are dataset-bound. Never reinterpret a registered table as raw,
    # even if its domain is inaccessible, its registration is inactive or ambiguous.
    registrations = await session.scalars(select(Dataset).where(Dataset.datasource_id == source.id))
    protected = {
        (d.source_table.casefold(), (d.source_schema or "").strip().casefold())
        for d in registrations
    }
    protected.update(
        (e.table_name.casefold(), (e.schema_name or "").casefold())
        for e in await session.scalars(
            select(TableCatalogEntry).where(
                TableCatalogEntry.tenant_id == tenant_id,
                TableCatalogEntry.datasource_id == source.id,
                TableCatalogEntry.is_active.is_(True),
                TableCatalogEntry.no_egress.is_(True),
            )
        )
    )

    def opaque_ref(table: TableMeta) -> str:
        return str(uuid.uuid5(source.id, _ref(table)))

    connector = connector_resolver(source)
    catalog = await connector.list_tables(include_columns=False)
    mark_ambiguous_names(catalog, ((t.schema_name, t.table_name) for t in catalog))
    candidates = []
    for table in catalog:
        schema = (table.schema_name or "").casefold()
        name = table.table_name.casefold()
        if (
            not name
            or table.ambiguous_qualified_name
            or schema in BLOCKED_SYSTEM_SCHEMAS
            or (name, schema) in protected
            or (name, "") in protected
            or (not schema and any(n == name for n, _ in protected))
            or len(_ref(table)) > 200
            or not all(
                re.fullmatch(r"[^\W\d]\w*", part)
                for part in (table.schema_name, table.table_name)
                if part
            )
        ):
            continue
        if anchored_table:
            anchor = anchored_table.strip().casefold()
            if (
                anchor != opaque_ref(table)
                and anchor != _ref(table).casefold()
                and (anchor != name or table.ambiguous_bare_name)
            ):
                continue
        if preferred_table_refs:
            pref_norm = {p.strip().casefold() for p in preferred_table_refs}
            if _ref(table).casefold() not in pref_norm and name not in pref_norm:
                continue
        candidates.append((_score(question, table), table))
    if not candidates:
        raise NotFoundError("未找到可查询的未建模表。", code="UNMODELED_TABLE_NOT_FOUND")
    top = sorted(candidates, key=lambda item: (-item[0], _ref(item[1])))[:5]
    # A choice must carry the actual table identity. A bare boolean cannot disambiguate.
    if len(top) > 1 and top[0][0] - top[1][0] <= 0.05:
        return ClarificationEvent(
            question="请选择本次要查询的单张未认证库表。",
            options=[
                ClarificationOption(
                    label=f"{index} · "
                    + business_label(t.comment or "", t.table_name, fallback="未认证数据表"),
                    value=opaque_ref(t),
                    anchored_table=opaque_ref(t),
                    datasource_id=str(source.id),
                )
                for index, (_, t) in enumerate(top, 1)
            ],
        )
    selected = top[0][1]
    details = await connector.list_tables(
        schema=selected.schema_name, table_name=selected.table_name
    )
    matches = [t for t in details if _ref(t) == _ref(selected)]
    if (
        len(matches) != 1
        or not matches[0].columns
        or matches[0].ambiguous_qualified_name
        or any(not column.name.strip() for column in matches[0].columns)
    ):
        raise NotFoundError("无法确认单表结构。", code="UNMODELED_SCHEMA_UNAVAILABLE")
    # Transient descriptors only. The trace, audit and guard have no semantic dataset ID.
    dataset = Dataset(
        source_schema=selected.schema_name,
        source_table=selected.table_name,
        columns_json=[c.model_dump() for c in matches[0].columns],
        allow_track2_sql=True,
    )
    return ResolvedDatasetBundle(
        domain=domain or Domain(name="未建模数据源"),
        dataset=dataset,
        datasource=source,
        dialect=normalize_dialect(source.engine_type),
        unmodeled=True,
        egress_dlp_level="L1",
    )
