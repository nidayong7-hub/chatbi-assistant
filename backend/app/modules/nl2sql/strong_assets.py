"""Local semantic bypass with explicit textual and authorization evidence."""

from __future__ import annotations

import re
import uuid
from difflib import SequenceMatcher

import sqlglot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer
from sqlglot import exp

from app.db.models.semantic import Dataset, Dimension, Domain, GoldenSQL, Metric
from app.modules.catalog_policy import ambiguous_datasets, column_grants, permitted_columns
from app.modules.nl2sql.context_builder import (
    _extract_python_deps,
    _validate_track1_golden,
    _validate_track2_golden,
)
from app.modules.nl2sql.table_catalog_retrieval import extract_core_business_terms
from app.modules.query_guard import UserSecurityContext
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


def usable_metric(metric: Metric, allowed: set[str] | None) -> bool:
    if not metric.is_active or metric.status != "certified":
        return False
    if metric.compute_mode == "python":
        deps = _extract_python_deps(metric)
        return bool(deps) and (allowed is None or deps <= allowed)
    try:
        expressions = sqlglot.parse(metric.expression_sql)
        if len(expressions) != 1 or expressions[0] is None:
            return False
        expr = expressions[0]
    except (sqlglot.errors.SqlglotError, ValueError, TypeError):
        return False
    if expr.find(exp.Table, exp.Query, exp.DDL, exp.DML):
        return False
    return allowed is None or all(c.name.casefold() in allowed for c in expr.find_all(exp.Column))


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
            metric, visible[did] if user_ctx.scopes is not None else None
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
        restricted = (
            {
                str(c["name"]).casefold()
                for c in dataset.columns_json or []
                if isinstance(c, dict) and c.get("name")
            }
            - visible[did]
            if user_ctx.scopes is not None
            else set()
        )
        sql, _ = _validate_track2_golden(
            golden,
            dataset=dataset,
            dialect=golden.dialect,
            restricted=restricted,
            sensitive_cols=set(),
        )
        if not sql:
            if not golden.spec_json or not visible[did]:
                continue
            dims = list(
                await session.scalars(
                    select(Dimension).where(
                        Dimension.tenant_id == tenant,
                        Dimension.dataset_id == did,
                        Dimension.is_active.is_(True),
                    )
                )
            )
            spec, _ = _validate_track1_golden(
                golden,
                dataset=dataset,
                metrics_by_code={
                    m.code.casefold(): m
                    for m in candidates.get(did, [])
                    if usable_metric(m, visible[did])
                },
                dims_by_code={d.code.casefold(): d for d in dims},
                allowed_col_names=visible[did],
                restricted=restricted,
                sensitive_dim_keys=set(),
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
