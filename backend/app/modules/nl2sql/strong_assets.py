"""Local exact semantic bypass. Never load vectors, SQL text or examples for ranking."""

from __future__ import annotations

import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.semantic import Dataset, Domain, GoldenSQL, Metric
from app.modules.query_guard import UserSecurityContext
from app.modules.semantic.schemas import SemanticSearchHit


def _normalize(label: str) -> str:
    return re.sub(r"\s+", "", label).casefold().strip("。？！!?，,")


async def recall_strong_assets(
    session: AsyncSession,
    *,
    question: str,
    user_ctx: UserSecurityContext,
    domain: Domain | None,
    allowed_datasource_ids: set[uuid.UUID],
) -> list[SemanticSearchHit]:
    """Match certified names/synonyms and verified full questions/variants only."""
    tenant = user_ctx.effective_tenant_id
    scope = (
        select(Dataset.id, Dataset.domain_id)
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
    domains = {
        did: dom for did, dom in await session.execute(scope) if user_ctx.dataset_allowed(did, dom)
    }
    if not domains:
        return []

    query = _normalize(question)
    hits: list[SemanticSearchHit] = []
    metrics = select(
        Metric.id,
        Metric.dataset_id,
        Metric.code,
        Metric.name,
        Metric.synonyms_json,
        Metric.no_egress,
    ).where(
        Metric.tenant_id == tenant,
        Metric.dataset_id.in_(domains),
        Metric.is_active.is_(True),
        Metric.status == "certified",
    )
    for mid, did, code, name, synonyms, protected in await session.execute(metrics):
        labels = [_normalize(s) for s in [name, *(synonyms or [])] if isinstance(s, str)]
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
        if not match:
            continue
        hits.append(
            SemanticSearchHit(
                entity_type="metric",
                id=mid,
                dataset_id=did,
                domain_id=domains[did],
                code=code,
                name=name,
                score=1.0 if query == match else 0.96,
                no_egress=protected,
                match_source="strong_asset",
                snippet="",
                metadata={
                    "status": "certified",
                    "match_reason": "certified_name"
                    if match == _normalize(name)
                    else "certified_synonym",
                    "matched_label": match,
                },
            )
        )
    goldens = select(
        GoldenSQL.id,
        GoldenSQL.dataset_id,
        GoldenSQL.code,
        GoldenSQL.question,
        GoldenSQL.variants_json,
        GoldenSQL.spec_json.is_not(None),
    ).where(
        GoldenSQL.tenant_id == tenant,
        GoldenSQL.dataset_id.in_(domains),
        GoldenSQL.is_verified.is_(True),
        GoldenSQL.status == "verified",
    )
    for gid, did, golden_code, prompt, variants, has_spec in await session.execute(goldens):
        if not query or query not in {
            _normalize(s) for s in [prompt, *(variants or [])] if isinstance(s, str)
        }:
            continue
        hits.append(
            SemanticSearchHit(
                entity_type="golden_sql",
                id=gid,
                dataset_id=did,
                domain_id=domains[did],
                code=golden_code,
                name="已验证标准问答",
                score=1.0,
                match_source="strong_asset",
                snippet="",
                metadata={
                    "is_verified": True,
                    "has_spec_json": has_spec,
                    "match_reason": "verified_question",
                    "matched_label": query,
                },
            )
        )
    return sorted(hits, key=lambda h: (-h.score, -len(h.metadata["matched_label"]), str(h.id)))
