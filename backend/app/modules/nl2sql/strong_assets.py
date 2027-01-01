"""Local semantic bypass with explicit textual and authorization evidence."""

from __future__ import annotations

import re
import uuid
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.db.models.datasources import DataSource
from app.db.models.semantic import (
    Dataset,
    Dimension,
    Domain,
    GoldenSQL,
    Metric,
    TableCatalogEntry,
)
from app.modules.access.engine import extract_column_names, restricted_columns_by_dataset
from app.modules.catalog_policy import (
    ambiguous_datasets,
    authorized_names,
    bound_to,
    column_grants,
    field_names,
    permitted_columns,
    physical_inventory,
    usable_metric,
)
from app.modules.nl2sql.context_builder import (
    _validate_track1_golden,
    _validate_track2_golden,
)
from app.modules.nl2sql.table_catalog_retrieval import extract_core_business_terms
from app.modules.query_guard import UserSecurityContext
from app.modules.query_guard.rules import normalize_dialect
from app.modules.semantic.schemas import SemanticSearchHit


def _normalize(label: str) -> str:
    return re.sub(r"\s+", "", label).casefold().strip("。？！!?，,")


GOLDEN_MIN_SIMILARITY = 0.88


def _content(text: str) -> str:
    return re.sub(
        r"^(?:请问|帮我查一下|请查询|查询)|(?:是多少|有多少|多少|呢|吗)$", "", text
    ).strip("，,")


def _golden_score(query: str, candidate: str) -> float:
    if query == candidate and query:
        return 1.0
    a, b = _content(query), _content(candidate)
    if min(len(a), len(b)) < 4:
        return 0.0
    # A high character ratio alone can hide a change of entity, time or negation.
    modifiers = r"今年|去年|本月|上月|本周|上周|今天|昨天|不|未|非|无|[0-9]+"
    if re.findall(modifiers, a) != re.findall(modifiers, b):
        return 0.0
    if a != b and extract_core_business_terms(a) != extract_core_business_terms(b):
        return 0.0
    ratio = SequenceMatcher(None, a, b, autojunk=False).ratio()
    return min(0.98, ratio) if ratio >= GOLDEN_MIN_SIMILARITY else 0.0


async def recall_strong_assets(
    session: AsyncSession,
    *,
    question: str,
    user_ctx: UserSecurityContext,
    domain: Domain | None,
    allowed_datasource_ids: set[uuid.UUID],
    dataset_id: uuid.UUID | None = None,
) -> list[SemanticSearchHit]:
    """Match usable certified measures and verified high-confidence questions locally."""
    tenant = user_ctx.effective_tenant_id
    scope = (
        select(Dataset)
        .options(defer(Dataset.embedding))
        .join(Domain, Domain.id == Dataset.domain_id)
        .where(
            Dataset.tenant_id == tenant,
            Domain.tenant_id == tenant,
            Domain.is_active.is_(True),
            Dataset.is_active.is_(True),
            Dataset.datasource_id.in_(allowed_datasource_ids),
            Dataset.domain_id.in_(user_ctx.allowed_domain_ids),
        )
    )
    if domain:
        scope = scope.where(Dataset.domain_id == domain.id)
    if user_ctx.scopes is not None:
        scope = scope.where(Dataset.id.in_(user_ctx.scopes))
    if dataset_id is not None:
        scope = scope.where(Dataset.id == dataset_id)
    ambiguous = await ambiguous_datasets(session, tenant)
    datasets = {
        ds.id: ds
        for ds in await session.scalars(scope)
        if ds.id not in ambiguous and user_ctx.dataset_allowed(ds.id, ds.domain_id)
    }
    if not datasets:
        return []
    grants = column_grants(user_ctx)
    visible = {
        did: {x.casefold() for x in permitted_columns(ds, grants.get(did, set()))}
        for did, ds in datasets.items()
    }
    dims_by_ds: dict[uuid.UUID, list[Dimension]] = {}
    for dim in await session.scalars(
        select(Dimension).where(
            Dimension.tenant_id == tenant,
            Dimension.dataset_id.in_(datasets),
            Dimension.is_active.is_(True),
        )
    ):
        dims_by_ds.setdefault(dim.dataset_id, []).append(dim)

    sensitive: dict[uuid.UUID, set[str]] = {did: set() for did in datasets}
    for did, ds in datasets.items():
        if user_ctx.scopes is None:
            visible[did] = authorized_names(ds, set())
        for dim in dims_by_ds.get(did, []):
            if dim.no_egress or dim.is_sensitive:
                sensitive[did].update(extract_column_names(dim.column_expr) or visible[did])
        visible[did] -= sensitive[did]
    src_ids = {ds.datasource_id for ds in datasets.values()}
    sources = {
        s.id: s
        for s in await session.scalars(
            select(DataSource).where(DataSource.tenant_id == tenant, DataSource.id.in_(src_ids))
        )
    }
    catalog = {
        e.dataset_id: e
        for e in await session.scalars(
            select(TableCatalogEntry).where(
                TableCatalogEntry.tenant_id == tenant,
                TableCatalogEntry.dataset_id.in_(datasets),
                TableCatalogEntry.is_active.is_(True),
            )
        )
        if e.dataset_id in datasets and bound_to(e, datasets[e.dataset_id])
    }
    restricted_by_ds = (
        await restricted_columns_by_dataset(session, tenant_id=tenant, dataset_ids=list(datasets))
        if user_ctx.scopes is not None
        else {}
    )
    dialect_by_ds: dict[uuid.UUID, str] = {}
    denied_by_ds: dict[uuid.UUID, set[str]] = {}
    for did, ds in datasets.items():
        src_obj = sources.get(ds.datasource_id)
        dialect_by_ds[did] = normalize_dialect(src_obj.engine_type if src_obj else "postgres")
        phys, _ = physical_inventory(catalog.get(did))
        denied = (
            phys | field_names(ds) | sensitive[did] | restricted_by_ds.get(did, set())
        ) - visible[did]
        denied |= sensitive[did]
        denied_by_ds[did] = denied
    query = _normalize(question)
    hits: list[SemanticSearchHit] = []
    metrics = (
        select(Metric)
        .options(defer(Metric.embedding))
        .where(
            Metric.tenant_id == tenant,
            Metric.dataset_id.in_(datasets),
            Metric.is_active.is_(True),
            Metric.status == "certified",
        )
    )
    candidates: dict[uuid.UUID, list[Metric]] = {}
    for metric in await session.scalars(metrics):
        candidates.setdefault(metric.dataset_id, []).append(metric)
        did = metric.dataset_id
        labels = [
            _normalize(s)
            for s in [metric.name, *(metric.synonyms_json or [])]
            if isinstance(s, str)
        ]
        match = max(
            (
                s
                for s in labels
                if len(s) >= 2
                and s in query
                and s not in {"数量", "总数", "地市", "时间", "状态", "总量", "占比", "金额"}
                and (
                    not s.isascii()
                    or re.search(rf"(?<![a-z0-9_]){re.escape(s)}(?![a-z0-9_])", query)
                )
            ),
            key=len,
            default="",
        )
        if not match or not usable_metric(
            metric,
            visible[did],
            denied=denied_by_ds[did],
            dialect=dialect_by_ds[did],
        ):
            continue
        hits.append(
            SemanticSearchHit(
                entity_type="metric",
                id=metric.id,
                dataset_id=did,
                domain_id=datasets[did].domain_id,
                code=metric.code,
                name=metric.name,
                score=1.0 if query == match else 0.96,
                no_egress=metric.no_egress,
                match_source="strong_asset",
                snippet="",
                metadata={
                    "status": "certified",
                    "match_reason": "certified_name"
                    if match == _normalize(metric.name)
                    else "certified_synonym",
                    "matched_label": match,
                    "residual_terms": extract_core_business_terms(
                        _content(query.replace(match, " ", 1).strip())
                    ),
                    "whole_question": query == match,
                },
            )
        )
    goldens = (
        select(GoldenSQL)
        .options(defer(GoldenSQL.embedding))
        .where(
            GoldenSQL.tenant_id == tenant,
            GoldenSQL.dataset_id.in_(datasets),
            GoldenSQL.is_verified.is_(True),
            GoldenSQL.status == "verified",
        )
    )
    for golden in await session.scalars(goldens):
        score = max(
            (
                _golden_score(query, _normalize(s))
                for s in [golden.question, *(golden.variants_json or [])]
                if isinstance(s, str)
            ),
            default=0.0,
        )
        if not score:
            continue
        did = golden.dataset_id
        dataset = datasets[did]
        restricted = field_names(dataset) - visible[did]
        sql, _ = _validate_track2_golden(
            golden,
            dataset=dataset,
            dialect=golden.dialect,
            restricted=restricted,
            sensitive_cols=sensitive[did],
        )
        if not sql:
            if golden.sql_text.strip() or not golden.spec_json or not visible[did]:
                continue
            dims = dims_by_ds.get(did, [])
            spec, _ = _validate_track1_golden(
                golden,
                dataset=dataset,
                metrics_by_code={
                    m.code.casefold(): m
                    for m in candidates.get(did, [])
                    if usable_metric(
                        m,
                        visible[did],
                        denied=denied_by_ds[did],
                        dialect=dialect_by_ds[did],
                    )
                },
                dims_by_code={d.code.casefold(): d for d in dims},
                allowed_col_names=visible[did],
                restricted=restricted,
                sensitive_dim_keys=sensitive[did],
                protected_filter_keys={
                    d.code.casefold() for d in dims if d.value_mode == "open_entity"
                },
            )
            if not spec:
                continue
        hits.append(
            SemanticSearchHit(
                entity_type="golden_sql",
                id=golden.id,
                dataset_id=did,
                domain_id=dataset.domain_id,
                code=golden.code,
                name="已验证标准问答",
                score=score,
                match_source="strong_asset",
                snippet="",
                metadata={
                    "is_verified": True,
                    "has_spec_json": bool(golden.spec_json),
                    "match_reason": "verified_question"
                    if score == 1
                    else "verified_similar_question",
                    "matched_label": query,
                    "residual_terms": [],
                    "whole_question": score == 1,
                },
            )
        )
    return sorted(hits, key=lambda h: (-h.score, -len(h.metadata["matched_label"]), str(h.id)))
