"""Embedding index lifecycle: initial build, incremental sync, invalidation, & isolation."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.logging import redact_text
from app.db.base import utc_now
from app.db.models.semantic import (
    BusinessRule,
    Dataset,
    Dimension,
    Domain,
    GoldenSQL,
    Metric,
    SemanticEmbedding,
    SemanticEmbeddingProfile,
    TableCatalogEntry,
)
from app.modules.access.engine import fields, restricted_columns_by_dataset
from app.modules.catalog_policy import (
    ambiguous_datasets,
    authorized_names,
    bound_to,
    field_names,
    permitted_columns,
    physical_inventory,
    safe_text,
)
from app.modules.query_guard.rules import normalize_dialect
from app.modules.semantic.embeddings.config import EmbeddingProfile
from app.modules.semantic.embeddings.provider import (
    EmbeddingProvider,
    EmbeddingProviderError,
    resolve_embedding_provider,
)
from app.modules.semantic.embeddings.texts import (
    EmbeddingDocument,
    build_dataset_document,
    build_dimension_document,
    build_golden_document,
    build_metric_document,
    build_rule_document,
    build_table_catalog_document,
)

logger = logging.getLogger("app.semantic.embeddings.indexer")

SyncMode = Literal["incremental", "build", "rebuild"]


_SKIP_REASON_MESSAGES: dict[str, str] = {
    "restricted_metadata": "元数据含受限、未分类字段或数据集存在歧义，已按安全策略跳过索引",
    "restricted_dependency": "指标表达式依赖受限或未分类字段，已按安全策略跳过索引",
    "no_egress_policy": "受防出网策略限制，已跳过外部向量索引",
    "no_egress_or_sensitive": "维度含敏感标记或受防出网策略限制，已跳过外部向量索引",
    "inactive": "资产或其所属业务域、数据集已停用，未纳入向量索引",
    "uncertified_python_metric": "Python 指标尚未认证，暂不纳入向量索引",
    "unverified_or_ineligible": "标准问答尚未验证或状态不符合索引资格，已跳过",
}
_DEFAULT_SKIP_REASON_MESSAGE = "未满足索引资格或受安全策略限制，已跳过"


def _safe_skip_reason_message(skip_reason: str) -> str:
    return _SKIP_REASON_MESSAGES.get(skip_reason, _DEFAULT_SKIP_REASON_MESSAGE)


@dataclass
class EmbeddingSyncReport:
    """Safe summary returned by build / incremental / rebuild operations (zero secrets/vectors)."""

    mode: SyncMode
    dry_run: bool
    profile: dict[str, Any] | None
    status: str
    total_candidates: int = 0
    eligible_count: int = 0
    embedded_count: int = 0
    skipped_unchanged: int = 0
    skipped_no_egress: int = 0
    skipped_ineligible: int = 0
    invalidated_count: int = 0
    failed_count: int = 0
    error_code: str | None = None
    error_reason: str | None = None
    per_type: dict[str, dict[str, int]] = field(default_factory=dict)
    skip_reason_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "dry_run": self.dry_run,
            "profile": self.profile,
            "status": self.status,
            "total_candidates": self.total_candidates,
            "eligible_count": self.eligible_count,
            "embedded_count": self.embedded_count,
            "skipped_unchanged": self.skipped_unchanged,
            "skipped_no_egress": self.skipped_no_egress,
            "skipped_ineligible": self.skipped_ineligible,
            "invalidated_count": self.invalidated_count,
            "failed_count": self.failed_count,
            "error_code": self.error_code,
            "error_reason": self.error_reason,
            "per_type": self.per_type,
            "skip_reason_counts": self.skip_reason_counts,
        }


async def load_embedding_documents(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID | None = None,
    domain_id: uuid.UUID | None = None,
    for_external: bool = False,
) -> list[EmbeddingDocument]:
    """Collect canonical semantic documents across all 6 types with tenant/CLS/no_egress filter."""
    dom_stmt = select(Domain)
    ds_stmt = select(Dataset)
    m_stmt = select(Metric)
    dim_stmt = select(Dimension)
    rule_stmt = select(BusinessRule)
    g_stmt = select(GoldenSQL)
    cat_stmt = select(TableCatalogEntry)
    if tenant_id is not None:
        dom_stmt = dom_stmt.where(Domain.tenant_id == tenant_id)
        ds_stmt = ds_stmt.where(Dataset.tenant_id == tenant_id)
        m_stmt = m_stmt.where(Metric.tenant_id == tenant_id)
        dim_stmt = dim_stmt.where(Dimension.tenant_id == tenant_id)
        rule_stmt = rule_stmt.where(BusinessRule.tenant_id == tenant_id)
        g_stmt = g_stmt.where(GoldenSQL.tenant_id == tenant_id)
        cat_stmt = cat_stmt.where(TableCatalogEntry.tenant_id == tenant_id)
    domains = {d.id: d for d in (await session.execute(dom_stmt)).scalars().all()}
    datasets = {d.id: d for d in (await session.execute(ds_stmt)).scalars().all()}

    from app.db.models.datasources import DataSource

    src_stmt = select(DataSource)
    if tenant_id is not None:
        src_stmt = src_stmt.where(DataSource.tenant_id == tenant_id)
    sources = {s.id: s for s in (await session.execute(src_stmt)).scalars().all()}

    entries = list(await session.scalars(cat_stmt))
    catalog = {
        e.dataset_id: e
        for e in entries
        if e.dataset_id in datasets and bound_to(e, datasets[e.dataset_id])
    }

    def _src_no_egress(ds_obj: Dataset | None, src_id: uuid.UUID | None = None) -> bool:
        target_id = ds_obj.datasource_id if ds_obj is not None else src_id
        if target_id is None:
            return False
        if ds_obj and ds_obj.id in catalog and catalog[ds_obj.id].no_egress:
            return True
        src = sources.get(target_id)
        return bool(src is not None and (src.connection_meta_json or {}).get("no_egress"))

    restricted_by_ds = await restricted_columns_by_dataset(session, tenant_id=tenant_id)
    ambiguous = await ambiguous_datasets(session, tenant_id)

    complete = {}
    from app.modules.access.engine import extract_column_names

    dims = list(await session.scalars(dim_stmt))
    for ds in datasets.values():
        physical, complete[ds.id] = physical_inventory(catalog.get(ds.id))
        denied = restricted_by_ds.setdefault(ds.id, set())
        denied.update(physical - authorized_names(ds, denied))
        denied.update(field_names(ds) - authorized_names(ds, denied))
    for dim in dims:
        if dim.dataset_id in datasets and (dim.is_sensitive or dim.no_egress):
            restricted_by_ds[dim.dataset_id].update(
                extract_column_names(dim.column_expr) or field_names(datasets[dim.dataset_id])
            )
    docs: list[EmbeddingDocument] = []

    for ds in datasets.values():
        if domain_id is not None and ds.domain_id != domain_id:
            continue
        docs.append(
            build_dataset_document(
                ds,
                domain=domains.get(ds.domain_id),
                restricted_cols=restricted_by_ds.get(ds.id),
                inventory_complete=complete[ds.id],
                source_no_egress=_src_no_egress(ds),
                for_external=for_external,
            )
        )

    for m in (await session.execute(m_stmt)).scalars().all():
        m_ds = datasets.get(m.dataset_id)
        if domain_id is not None and (m_ds is None or m_ds.domain_id != domain_id):
            continue
        m_src = sources.get(m_ds.datasource_id) if m_ds is not None else None
        m_dialect = normalize_dialect(m_src.engine_type) if m_src is not None else "postgres"
        docs.append(
            build_metric_document(
                m,
                ds=m_ds,
                restricted_cols=restricted_by_ds.get(m.dataset_id),
                inventory_complete=complete.get(m_ds.id, False) if m_ds is not None else False,
                domain=domains.get(m_ds.domain_id) if m_ds else None,
                source_no_egress=_src_no_egress(m_ds),
                for_external=for_external,
                dialect=m_dialect,
            )
        )

    for dim in dims:
        d_ds = datasets.get(dim.dataset_id)
        if domain_id is not None and (d_ds is None or d_ds.domain_id != domain_id):
            continue
        docs.append(
            build_dimension_document(
                dim,
                ds=d_ds,
                domain=domains.get(d_ds.domain_id) if d_ds else None,
                restricted_cols=restricted_by_ds.get(dim.dataset_id),
                source_no_egress=_src_no_egress(d_ds),
                for_external=for_external,
            )
        )

    for rule in (await session.execute(rule_stmt)).scalars().all():
        if domain_id is not None and rule.domain_id != domain_id:
            continue
        r_ds = datasets.get(rule.dataset_id) if rule.dataset_id else None
        docs.append(
            build_rule_document(
                rule,
                ds=r_ds,
                domain=domains.get(rule.domain_id),
                source_no_egress=_src_no_egress(r_ds),
                for_external=for_external,
            )
        )

    for g in (await session.execute(g_stmt)).scalars().all():
        g_ds = datasets.get(g.dataset_id)
        if domain_id is not None and (g_ds is None or g_ds.domain_id != domain_id):
            continue
        docs.append(
            build_golden_document(
                g,
                ds=g_ds,
                domain=domains.get(g_ds.domain_id) if g_ds else None,
                source_no_egress=_src_no_egress(g_ds),
                for_external=for_external,
            )
        )

    for entry in entries:
        if domain_id is not None and entry.domain_id != domain_id:
            continue
        e_ds = datasets.get(entry.dataset_id) if entry.dataset_id else None
        e_dom = domains.get(entry.domain_id) if entry.domain_id else None
        # Shared vectors may only contain metadata safe for every role, including after drift.
        allowed = set()
        if e_ds and e_ds.id not in ambiguous and bound_to(entry, e_ds):
            excluded = restricted_by_ds.get(e_ds.id, set())
            allowed = permitted_columns(
                e_ds, {c for c in fields(e_ds) if c.casefold() not in excluded}
            )
        docs.append(
            build_table_catalog_document(
                entry,
                domain=e_dom,
                ds=e_ds,
                allowed_columns=allowed,
                source_no_egress=_src_no_egress(e_ds, entry.datasource_id),
                for_external=for_external,
            )
        )

    # Recheck all free-text document types, including domain rules and dimensions.
    for idx, doc in enumerate(docs):
        if doc.skip_reason or not doc.text:
            continue
        ids = (
            [doc.dataset_id]
            if doc.dataset_id
            else [ds.id for ds in datasets.values() if ds.domain_id == doc.domain_id]
        )
        if any(
            did in ambiguous
            or not safe_text(
                doc.text,
                restricted_by_ds.get(did, set()),
                complete.get(did, False)
                or doc.entity_type in {"dataset", "metric", "table_catalog"},
            )
            for did in ids
        ):
            docs[idx] = replace(doc, text="", content_hash="", skip_reason="restricted_metadata")
    return docs


async def invalidate_entity_embeddings(
    session: AsyncSession,
    *,
    entity_type: str,
    entity_id: uuid.UUID,
    tenant_id: uuid.UUID | None = None,
    delete_rows: bool = False,
) -> int:
    """Clear vectors or delete rows across ALL model profiles when entity is disabled/deleted."""
    conds = [
        SemanticEmbedding.entity_type == entity_type,
        SemanticEmbedding.entity_id == entity_id,
    ]
    if tenant_id is not None:
        conds.append(SemanticEmbedding.tenant_id == tenant_id)
    if delete_rows:
        res = await session.execute(delete(SemanticEmbedding).where(*conds))
        return int(getattr(res, "rowcount", 0) or 0)

    res = await session.execute(
        update(SemanticEmbedding)
        .where(*conds)
        .values(
            status="invalidated",
            embedding=None,
            error_code="ENTITY_INVALIDATED",
            error_message="实体已停用或删除，向量索引已失效",
            updated_at=utc_now(),
        )
    )
    return int(getattr(res, "rowcount", 0) or 0)


async def invalidate_domain_embeddings(
    session: AsyncSession,
    *,
    domain_id: uuid.UUID,
    tenant_id: uuid.UUID | None = None,
    delete_rows: bool = False,
) -> int:
    """Invalidate or remove all embeddings belonging to a domain."""
    conds = [SemanticEmbedding.domain_id == domain_id]
    if tenant_id is not None:
        conds.append(SemanticEmbedding.tenant_id == tenant_id)
    if delete_rows:
        res = await session.execute(delete(SemanticEmbedding).where(*conds))
        return int(getattr(res, "rowcount", 0) or 0)
    res = await session.execute(
        update(SemanticEmbedding)
        .where(*conds)
        .values(
            status="invalidated",
            embedding=None,
            error_code="DOMAIN_INVALIDATED",
            error_message="业务域已停用、删除或变更出网策略，向量索引已失效",
            updated_at=utc_now(),
        )
    )
    return int(getattr(res, "rowcount", 0) or 0)


async def invalidate_dataset_embeddings(
    session: AsyncSession,
    *,
    dataset_id: uuid.UUID,
    tenant_id: uuid.UUID | None = None,
    delete_rows: bool = False,
) -> int:
    """Invalidate or remove all embeddings scoped to a dataset."""
    conds = [SemanticEmbedding.dataset_id == dataset_id]
    if tenant_id is not None:
        conds.append(SemanticEmbedding.tenant_id == tenant_id)
    if delete_rows:
        res = await session.execute(delete(SemanticEmbedding).where(*conds))
        return int(getattr(res, "rowcount", 0) or 0)
    res = await session.execute(
        update(SemanticEmbedding)
        .where(*conds)
        .values(
            status="invalidated",
            embedding=None,
            error_code="DATASET_INVALIDATED",
            error_message="数据集已停用、删除或变更出网策略，向量索引已失效",
            updated_at=utc_now(),
        )
    )
    return int(getattr(res, "rowcount", 0) or 0)


async def mark_entity_stale(
    session: AsyncSession,
    *,
    entity_type: str,
    entity_id: uuid.UUID,
    tenant_id: uuid.UUID | None = None,
) -> int:
    """Mark existing vectors stale after metadata edits so retrieval ignores outdated vectors."""
    conds = [
        SemanticEmbedding.entity_type == entity_type,
        SemanticEmbedding.entity_id == entity_id,
        SemanticEmbedding.status == "ready",
    ]
    if tenant_id is not None:
        conds.append(SemanticEmbedding.tenant_id == tenant_id)
    res = await session.execute(
        update(SemanticEmbedding).where(*conds).values(status="stale", updated_at=utc_now())
    )
    return int(getattr(res, "rowcount", 0) or 0)


async def _get_or_create_profile_row(
    session: AsyncSession,
    profile: EmbeddingProfile,
    *,
    tenant_id: uuid.UUID,
) -> SemanticEmbeddingProfile:
    row = (
        await session.execute(
            select(SemanticEmbeddingProfile).where(
                SemanticEmbeddingProfile.tenant_id == tenant_id,
                SemanticEmbeddingProfile.model_name == profile.model_name,
                SemanticEmbeddingProfile.model_version == profile.model_version,
                SemanticEmbeddingProfile.dimension == profile.dimension,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = SemanticEmbeddingProfile(
            tenant_id=tenant_id,
            provider=profile.provider,
            model_name=profile.model_name,
            model_version=profile.model_version,
            dimension=profile.dimension,
            is_active=True,
            status="empty",
        )
        session.add(row)
        await session.flush()
    return row


class SemanticEmbeddingIndexer:
    """Manages initial build, idempotent incremental sync, invalidation, & profile isolation."""

    def __init__(self, *, session: AsyncSession, provider: EmbeddingProvider) -> None:
        self._session = session
        self._provider = provider

    async def sync(
        self,
        *,
        mode: SyncMode = "incremental",
        tenant_id: uuid.UUID | None = None,
        domain_id: uuid.UUID | None = None,
        dry_run: bool = False,
        deactivate_other_profiles: bool = False,
    ) -> EmbeddingSyncReport:
        from app.db.models.tenant import DEFAULT_TENANT_ID

        eff_tenant_id = tenant_id or DEFAULT_TENANT_ID
        profile = self._provider.profile
        report = EmbeddingSyncReport(
            mode=mode,
            dry_run=dry_run,
            profile=profile.to_safe_dict(),
            status="pending",
        )

        docs = await load_embedding_documents(
            self._session,
            tenant_id=eff_tenant_id,
            domain_id=domain_id,
            for_external=profile.is_external_endpoint,
        )
        report.total_candidates = len(docs)
        if not dry_run:
            protected = {
                doc.dataset_id for doc in docs if doc.entity_type == "dataset" and doc.no_egress
            }
            if protected:
                await self._session.execute(
                    update(SemanticEmbedding)
                    .where(
                        SemanticEmbedding.tenant_id == eff_tenant_id,
                        SemanticEmbedding.dataset_id.in_(protected),
                    )
                    .values(status="blocked_no_egress", embedding=None, no_egress=True)
                )
                await self._session.execute(
                    update(Dataset)
                    .where(Dataset.tenant_id == eff_tenant_id, Dataset.id.in_(protected))
                    .values(embedding=None)
                )
                await self._session.execute(
                    update(Metric)
                    .where(Metric.tenant_id == eff_tenant_id, Metric.dataset_id.in_(protected))
                    .values(embedding=None)
                )
                await self._session.execute(
                    update(GoldenSQL)
                    .where(
                        GoldenSQL.tenant_id == eff_tenant_id, GoldenSQL.dataset_id.in_(protected)
                    )
                    .values(embedding=None)
                )

        existing_stmt = select(SemanticEmbedding).where(
            SemanticEmbedding.tenant_id == eff_tenant_id,
            SemanticEmbedding.model_name == profile.model_name,
            SemanticEmbedding.model_version == profile.model_version,
            SemanticEmbedding.dimension == profile.dimension,
        )
        if domain_id is not None:
            existing_stmt = existing_stmt.where(SemanticEmbedding.domain_id == domain_id)
        existing_rows = {
            (r.entity_type, r.entity_id): r
            for r in (await self._session.execute(existing_stmt)).scalars().all()
        }
        all_profile_rows_by_key: dict[tuple[str, uuid.UUID], list[SemanticEmbedding]] = {}
        if docs:
            all_existing_stmt = select(SemanticEmbedding).where(
                SemanticEmbedding.tenant_id == eff_tenant_id,
                SemanticEmbedding.entity_id.in_({d.entity_id for d in docs}),
            )
            for row in (await self._session.execute(all_existing_stmt)).scalars().all():
                all_profile_rows_by_key.setdefault((row.entity_type, row.entity_id), []).append(row)

        def _bump(etype: str, field_name: str) -> None:
            bucket = report.per_type.setdefault(etype, {})
            bucket[field_name] = bucket.get(field_name, 0) + 1

        seen_keys: set[tuple[str, uuid.UUID]] = set()
        to_embed: list[EmbeddingDocument] = []
        force_rebuild = mode == "rebuild"
        cleared_stale = False

        for doc in docs:
            key = (doc.entity_type, doc.entity_id)
            seen_keys.add(key)
            existing = existing_rows.get(key)
            if doc.skip_reason is not None:
                report.skip_reason_counts[doc.skip_reason] = (
                    report.skip_reason_counts.get(doc.skip_reason, 0) + 1
                )
                safe_skip_msg = _safe_skip_reason_message(doc.skip_reason)
                if doc.skip_reason in ("no_egress_policy", "no_egress_or_sensitive"):
                    report.skipped_no_egress += 1
                    _bump(doc.entity_type, "skipped_no_egress")
                    target_rows = [existing] if existing is not None else []
                else:
                    report.skipped_ineligible += 1
                    _bump(doc.entity_type, "skipped_ineligible")
                    target_rows = all_profile_rows_by_key.get(key, [])
                for target_row in target_rows:
                    if target_row.status != "invalidated":
                        report.invalidated_count += 1
                        _bump(doc.entity_type, "invalidated")
                        if not dry_run:
                            target_row.status = (
                                "blocked_no_egress"
                                if doc.skip_reason in ("no_egress_policy", "no_egress_or_sensitive")
                                else "invalidated"
                            )
                            target_row.embedding = None
                            target_row.no_egress = doc.no_egress
                            target_row.is_sensitive = doc.is_sensitive
                            target_row.error_code = doc.skip_reason.upper()
                            target_row.error_message = safe_skip_msg
                            cleared_stale = True
                if not dry_run and doc.skip_reason in (
                    "no_egress_policy",
                    "no_egress_or_sensitive",
                    "restricted_dependency",
                    "restricted_metadata",
                ):
                    if doc.entity_type == "dataset":
                        res_skip = await self._session.execute(
                            update(Dataset)
                            .where(
                                Dataset.tenant_id == eff_tenant_id,
                                Dataset.id == doc.entity_id,
                                Dataset.embedding.is_not(None),
                            )
                            .values(embedding=None)
                        )
                        if (getattr(res_skip, "rowcount", 0) or 0) > 0:
                            cleared_stale = True
                    elif doc.entity_type == "metric":
                        res_skip = await self._session.execute(
                            update(Metric)
                            .where(
                                Metric.tenant_id == eff_tenant_id,
                                Metric.id == doc.entity_id,
                                Metric.embedding.is_not(None),
                            )
                            .values(embedding=None)
                        )
                        if (getattr(res_skip, "rowcount", 0) or 0) > 0:
                            cleared_stale = True
                    elif doc.entity_type == "golden_sql":
                        res_skip = await self._session.execute(
                            update(GoldenSQL)
                            .where(
                                GoldenSQL.tenant_id == eff_tenant_id,
                                GoldenSQL.id == doc.entity_id,
                                GoldenSQL.embedding.is_not(None),
                            )
                            .values(embedding=None)
                        )
                        if (getattr(res_skip, "rowcount", 0) or 0) > 0:
                            cleared_stale = True
                continue

            report.eligible_count += 1
            _bump(doc.entity_type, "eligible")
            is_up_to_date = (
                not force_rebuild
                and existing is not None
                and existing.status == "ready"
                and existing.content_hash == doc.content_hash
                and existing.embedding is not None
                and len(existing.embedding) == profile.dimension
            )
            if is_up_to_date:
                report.skipped_unchanged += 1
                _bump(doc.entity_type, "unchanged")
                continue
            to_embed.append(doc)

        # Invalidate orphan embeddings whose entities were deleted
        for key, row in existing_rows.items():
            if key not in seen_keys and row.status != "invalidated":
                report.invalidated_count += 1
                _bump(row.entity_type, "invalidated")
                if not dry_run:
                    row.status = "invalidated"
                    row.embedding = None
                    row.error_code = "ENTITY_DELETED"
                    row.error_message = "原语义资产已删除，向量索引已失效"

        if dry_run:
            report.embedded_count = len(to_embed)
            report.status = "dry_run"
            return report

        # Synchronously invalidate any existing vectors across ALL model/version/dimension
        # profiles whose content_hash differs from the new corpus hash, and independently clear
        # legacy Dataset/Metric/GoldenSQL embedding columns whenever they cannot be confirmed to
        # match doc.content_hash (e.g., no current-profile row, legacy-only vector, or profile
        # switch). Commit BEFORE calling embed_texts so failed or aborted rebuilds leave no
        # stale vectors readable by retrieval.
        legacy_table_map: dict[str, type[Dataset] | type[Metric] | type[GoldenSQL]] = {
            "dataset": Dataset,
            "metric": Metric,
            "golden_sql": GoldenSQL,
        }
        for doc in to_embed:
            key = (doc.entity_type, doc.entity_id)
            prev = existing_rows.get(key)
            all_rows = all_profile_rows_by_key.get(key, [])
            mismatched_any = False
            for row in all_rows:
                if row.content_hash != doc.content_hash:
                    mismatched_any = True
                    if row.status == "ready" or row.embedding is not None:
                        row.status = "stale"
                        row.embedding = None
                        row.error_code = "CONTENT_CHANGED"
                        row.error_message = "文档内容或过滤策略已变更，旧向量已失效等待重建"
                        report.invalidated_count += 1
                        _bump(doc.entity_type, "invalidated")
                        cleared_stale = True
            legacy_model = legacy_table_map.get(doc.entity_type)
            if legacy_model is not None and (
                prev is None or prev.status != "ready" or mismatched_any
            ):
                res_legacy = await self._session.execute(
                    update(legacy_model)
                    .where(
                        legacy_model.tenant_id == eff_tenant_id,
                        legacy_model.id == doc.entity_id,
                        legacy_model.embedding.is_not(None),
                    )
                    .values(embedding=None)
                )
                if (getattr(res_legacy, "rowcount", 0) or 0) > 0:
                    cleared_stale = True
        if cleared_stale:
            await self._session.flush()
            await self._session.commit()

        prof_row = await _get_or_create_profile_row(self._session, profile, tenant_id=eff_tenant_id)
        prof_row.provider = profile.provider
        prof_row.is_active = True
        prof_row.status = "building"
        prof_row.last_error_code = None
        prof_row.last_error_message = None

        if deactivate_other_profiles:
            await self._session.execute(
                update(SemanticEmbeddingProfile)
                .where(
                    SemanticEmbeddingProfile.tenant_id == eff_tenant_id,
                    SemanticEmbeddingProfile.id != prof_row.id,
                )
                .values(is_active=False, updated_at=utc_now())
            )

        batch_size = max(1, profile.batch_size)
        now = utc_now()
        for start in range(0, len(to_embed), batch_size):
            batch = to_embed[start : start + batch_size]
            try:
                vectors = await self._provider.embed_texts(
                    [d.text for d in batch],
                    content_kind="schema",
                    no_egress=any(d.no_egress for d in batch),
                )
            except EmbeddingProviderError as exc:
                safe_msg = redact_text(exc.detail)
                report.error_code = exc.code
                report.error_reason = safe_msg
                for d in batch:
                    report.failed_count += 1
                    _bump(d.entity_type, "failed")
                    row_existing = existing_rows.get((d.entity_type, d.entity_id))
                    if row_existing is None:
                        new_row = SemanticEmbedding(
                            tenant_id=eff_tenant_id,
                            entity_type=d.entity_type,
                            entity_id=d.entity_id,
                            domain_id=d.domain_id,
                            dataset_id=d.dataset_id,
                            provider=profile.provider,
                            model_name=profile.model_name,
                            model_version=profile.model_version,
                            dimension=profile.dimension,
                            content_hash=d.content_hash,
                            status="failed",
                            no_egress=d.no_egress,
                            is_sensitive=d.is_sensitive,
                            embedding=None,
                            error_code=exc.code,
                            error_message=safe_msg,
                        )
                        self._session.add(new_row)
                        existing_rows[(d.entity_type, d.entity_id)] = new_row
                    else:
                        row_existing.status = "failed"
                        row_existing.embedding = None
                        row_existing.error_code = exc.code
                        row_existing.error_message = safe_msg
                # Stop immediately on auth/config/dimension/external-block errors
                if exc.code in {
                    "EMBEDDING_AUTH_ERROR",
                    "EMBEDDING_FORBIDDEN",
                    "EMBEDDING_DIMENSION_MISMATCH",
                    "EMBEDDING_EXTERNAL_DISABLED",
                    "EMBEDDING_API_KEY_MISSING",
                    "EMBEDDING_SSRF_BLOCKED",
                    "EMBEDDING_NON_FINITE_VECTOR",
                    "EMBEDDING_ZERO_VECTOR",
                    "NO_EGRESS_POLICY",
                }:
                    for rem in to_embed[start + batch_size :]:
                        report.failed_count += 1
                        _bump(rem.entity_type, "failed")
                    break
                continue

            for doc, vec in zip(batch, vectors, strict=True):
                row_cur = existing_rows.get((doc.entity_type, doc.entity_id))
                if row_cur is None:
                    created_row = SemanticEmbedding(
                        tenant_id=eff_tenant_id,
                        entity_type=doc.entity_type,
                        entity_id=doc.entity_id,
                        domain_id=doc.domain_id,
                        dataset_id=doc.dataset_id,
                        provider=profile.provider,
                        model_name=profile.model_name,
                        model_version=profile.model_version,
                        dimension=profile.dimension,
                        content_hash=doc.content_hash,
                        status="ready",
                        no_egress=doc.no_egress,
                        is_sensitive=doc.is_sensitive,
                        embedding=vec,
                        error_code=None,
                        error_message=None,
                        indexed_at=now,
                    )
                    self._session.add(created_row)
                    existing_rows[(doc.entity_type, doc.entity_id)] = created_row
                else:
                    row_cur.domain_id = doc.domain_id
                    row_cur.dataset_id = doc.dataset_id
                    row_cur.provider = profile.provider
                    row_cur.content_hash = doc.content_hash
                    row_cur.status = "ready"
                    row_cur.no_egress = doc.no_egress
                    row_cur.is_sensitive = doc.is_sensitive
                    row_cur.embedding = vec
                    row_cur.error_code = None
                    row_cur.error_message = None
                    row_cur.indexed_at = now
                report.embedded_count += 1
                _bump(doc.entity_type, "embedded")

        await self._session.flush()

        # Recompute tenant-scoped profile stats (not just single-domain slice)
        prof_rows = (
            (
                await self._session.execute(
                    select(SemanticEmbedding).where(
                        SemanticEmbedding.tenant_id == eff_tenant_id,
                        SemanticEmbedding.model_name == profile.model_name,
                        SemanticEmbedding.model_version == profile.model_version,
                        SemanticEmbedding.dimension == profile.dimension,
                    )
                )
            )
            .scalars()
            .all()
        )
        global_ready = sum(1 for r in prof_rows if r.status == "ready" and r.embedding is not None)
        global_failed = sum(1 for r in prof_rows if r.status == "failed")
        global_no_egress = sum(1 for r in prof_rows if r.status == "blocked_no_egress")
        prof_row.total_assets = max(report.eligible_count, global_ready + global_failed)
        prof_row.indexed_assets = global_ready
        prof_row.skipped_no_egress = global_no_egress
        prof_row.failed_assets = global_failed
        prof_row.last_indexed_at = now if report.embedded_count > 0 else prof_row.last_indexed_at
        prof_row.last_error_code = report.error_code
        prof_row.last_error_message = report.error_reason

        if report.eligible_count == 0 and global_ready == 0:
            prof_row.status = "empty"
        elif report.failed_count == 0 and (
            report.embedded_count + report.skipped_unchanged >= report.eligible_count
        ):
            prof_row.status = "ready"
        elif global_ready > 0:
            prof_row.status = "partial"
        else:
            prof_row.status = "failed"

        report.status = prof_row.status
        await self._session.commit()
        return report


async def get_embedding_index_status(
    session: AsyncSession,
    settings: Settings,
    *,
    tenant_id: uuid.UUID | None = None,
    domain_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Return safe readiness and isolation status for configured and existing profiles."""
    from app.db.models.tenant import DEFAULT_TENANT_ID

    eff_tenant_id = tenant_id or DEFAULT_TENANT_ID
    profile, _provider, err_code, err_reason = resolve_embedding_provider(settings)
    profiles = (
        (
            await session.execute(
                select(SemanticEmbeddingProfile)
                .where(SemanticEmbeddingProfile.tenant_id == eff_tenant_id)
                .order_by(SemanticEmbeddingProfile.updated_at.desc())
            )
        )
        .scalars()
        .all()
    )
    active_counts: dict[str, dict[str, int]] = {}
    ready_count = 0
    if profile is not None:
        stmt = select(SemanticEmbedding).where(
            SemanticEmbedding.tenant_id == eff_tenant_id,
            SemanticEmbedding.model_name == profile.model_name,
            SemanticEmbedding.model_version == profile.model_version,
            SemanticEmbedding.dimension == profile.dimension,
        )
        if domain_id is not None:
            stmt = stmt.where(SemanticEmbedding.domain_id == domain_id)
        for row in (await session.execute(stmt)).scalars().all():
            bucket = active_counts.setdefault(row.entity_type, {})
            bucket[row.status] = bucket.get(row.status, 0) + 1
            if row.status == "ready" and row.embedding is not None:
                ready_count += 1

    return {
        "configured": err_code is None and profile is not None,
        "provider": settings.embedding_provider,
        "error_code": err_code,
        "error_reason": err_reason,
        "active_profile": profile.to_safe_dict() if profile is not None else None,
        "active_profile_ready_vectors": ready_count,
        "active_profile_counts": active_counts,
        "profiles": [
            {
                "id": str(p.id),
                "provider": p.provider,
                "model_name": p.model_name,
                "model_version": p.model_version,
                "dimension": p.dimension,
                "is_active": p.is_active,
                "status": p.status,
                "total_assets": p.total_assets,
                "indexed_assets": p.indexed_assets,
                "skipped_no_egress": p.skipped_no_egress,
                "failed_assets": p.failed_assets,
                "last_indexed_at": p.last_indexed_at.isoformat() if p.last_indexed_at else None,
                "last_error_code": p.last_error_code,
                "last_error_message": p.last_error_message,
            }
            for p in profiles
        ],
    }


async def list_embedding_entries(
    session: AsyncSession,
    settings: Settings,
    *,
    tenant_id: uuid.UUID | None = None,
    domain_id: uuid.UUID | None = None,
    entity_type: str | None = None,
    status: str | None = None,
    profile_scope: Literal["active", "all"] = "active",
    include_unindexed: bool = True,
    search: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """Return non-secret vector index entries plus unindexed semantic assets for UI visibility."""
    from app.db.models.tenant import DEFAULT_TENANT_ID

    eff_tenant_id = tenant_id or DEFAULT_TENANT_ID
    profile, _provider, _err_code, _err_reason = resolve_embedding_provider(settings)

    domains = {
        d.id: d
        for d in (await session.execute(select(Domain).where(Domain.tenant_id == eff_tenant_id)))
        .scalars()
        .all()
    }
    datasets = {
        d.id: d
        for d in (await session.execute(select(Dataset).where(Dataset.tenant_id == eff_tenant_id)))
        .scalars()
        .all()
    }
    metrics = {
        m.id: m
        for m in (await session.execute(select(Metric).where(Metric.tenant_id == eff_tenant_id)))
        .scalars()
        .all()
    }
    dimensions = {
        d.id: d
        for d in (
            await session.execute(select(Dimension).where(Dimension.tenant_id == eff_tenant_id))
        )
        .scalars()
        .all()
    }
    rules = {
        r.id: r
        for r in (
            await session.execute(
                select(BusinessRule).where(BusinessRule.tenant_id == eff_tenant_id)
            )
        )
        .scalars()
        .all()
    }
    goldens = {
        g.id: g
        for g in (
            await session.execute(select(GoldenSQL).where(GoldenSQL.tenant_id == eff_tenant_id))
        )
        .scalars()
        .all()
    }
    catalogs = {
        c.id: c
        for c in (
            await session.execute(
                select(TableCatalogEntry).where(TableCatalogEntry.tenant_id == eff_tenant_id)
            )
        )
        .scalars()
        .all()
    }

    def _resolve_asset(
        et: str, eid: uuid.UUID
    ) -> tuple[str, str, uuid.UUID | None, uuid.UUID | None, bool]:
        if et == "dataset":
            ds = datasets.get(eid)
            if ds:
                return ds.name, ds.code, ds.domain_id, ds.id, not ds.is_active
        elif et == "metric":
            m = metrics.get(eid)
            if m:
                ds = datasets.get(m.dataset_id)
                return (
                    m.name,
                    m.code,
                    ds.domain_id if ds else None,
                    m.dataset_id,
                    m.status != "certified",
                )
        elif et == "dimension":
            d = dimensions.get(eid)
            if d:
                ds = datasets.get(d.dataset_id)
                return d.name, d.code, ds.domain_id if ds else None, d.dataset_id, False
        elif et == "business_rule":
            r = rules.get(eid)
            if r:
                ds = datasets.get(r.dataset_id) if r.dataset_id else None
                return r.title, r.rule_type, r.domain_id, r.dataset_id, not r.is_active
        elif et == "golden_sql":
            g = goldens.get(eid)
            if g:
                ds = datasets.get(g.dataset_id)
                return (
                    g.question[:80],
                    g.code or "golden_sql",
                    ds.domain_id if ds else None,
                    g.dataset_id,
                    False,
                )
        elif et == "table_catalog":
            c = catalogs.get(eid)
            if c:
                code_text = f"{c.schema_name}.{c.table_name}" if c.schema_name else c.table_name
                return (
                    c.display_name or code_text,
                    code_text,
                    c.domain_id,
                    c.dataset_id,
                    not c.is_active,
                )
        return str(eid)[:8], et, None, None, True

    emb_stmt = (
        select(SemanticEmbedding)
        .where(SemanticEmbedding.tenant_id == eff_tenant_id)
        .order_by(SemanticEmbedding.updated_at.desc(), SemanticEmbedding.created_at.desc())
    )
    if profile_scope == "active" and profile is not None:
        emb_stmt = emb_stmt.where(
            SemanticEmbedding.model_name == profile.model_name,
            SemanticEmbedding.model_version == profile.model_version,
            SemanticEmbedding.dimension == profile.dimension,
        )
    emb_rows = list((await session.execute(emb_stmt)).scalars().all())

    entries: list[dict[str, Any]] = []
    seen_active_keys: set[tuple[str, uuid.UUID]] = set()
    status_summary: dict[str, int] = {}

    for row in emb_rows:
        name, code, dom_id, ds_id, is_orphan = _resolve_asset(row.entity_type, row.entity_id)
        eff_dom_id = row.domain_id or dom_id
        if domain_id is not None and eff_dom_id != domain_id:
            continue
        if entity_type and row.entity_type != entity_type:
            continue
        has_vector = row.embedding is not None and len(row.embedding) > 0
        eff_status = "deleted_orphan" if is_orphan and row.status != "invalidated" else row.status
        if profile is not None and (
            row.model_name != profile.model_name
            or row.model_version != profile.model_version
            or row.dimension != profile.dimension
        ):
            seen_active_key = False
        else:
            seen_active_keys.add((row.entity_type, row.entity_id))
            seen_active_key = True

        status_summary[eff_status] = status_summary.get(eff_status, 0) + 1
        entries.append(
            {
                "id": str(row.id),
                "entity_type": row.entity_type,
                "entity_id": str(row.entity_id),
                "entity_name": name,
                "entity_code": code,
                "domain_id": str(eff_dom_id) if eff_dom_id else None,
                "domain_name": (
                    domains[eff_dom_id].name if eff_dom_id and eff_dom_id in domains else None
                ),
                "dataset_id": str(row.dataset_id or ds_id) if (row.dataset_id or ds_id) else None,
                "provider": row.provider,
                "model_name": row.model_name,
                "model_version": row.model_version,
                "dimension": row.dimension,
                "is_current_profile": seen_active_key,
                "content_hash": row.content_hash[:12] if row.content_hash else "",
                "status": eff_status,
                "has_vector": has_vector,
                "vector_dim": len(row.embedding) if has_vector and row.embedding else 0,
                "no_egress": row.no_egress,
                "is_sensitive": row.is_sensitive,
                "error_code": row.error_code,
                "error_message": row.error_message,
                "indexed_at": row.indexed_at.isoformat() if row.indexed_at else None,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
        )

    # Include unindexed semantic assets in active scope so users can spot pending additions.
    if profile_scope == "active" and include_unindexed and (not status or status == "unindexed"):
        candidates: list[tuple[str, uuid.UUID, str, str, uuid.UUID | None, uuid.UUID | None]] = []
        for ds in datasets.values():
            if ds.is_active:
                candidates.append(("dataset", ds.id, ds.name, ds.code, ds.domain_id, ds.id))
        for m in metrics.values():
            m_ds = datasets.get(m.dataset_id)
            candidates.append(
                ("metric", m.id, m.name, m.code, m_ds.domain_id if m_ds else None, m.dataset_id)
            )
        for d in dimensions.values():
            d_ds = datasets.get(d.dataset_id)
            candidates.append(
                ("dimension", d.id, d.name, d.code, d_ds.domain_id if d_ds else None, d.dataset_id)
            )
        for r in rules.values():
            if r.is_active:
                candidates.append(
                    ("business_rule", r.id, r.title, r.rule_type, r.domain_id, r.dataset_id)
                )
        for g in goldens.values():
            g_ds = datasets.get(g.dataset_id)
            candidates.append(
                (
                    "golden_sql",
                    g.id,
                    g.question[:80],
                    g.code or "golden_sql",
                    g_ds.domain_id if g_ds else None,
                    g.dataset_id,
                )
            )
        for c in catalogs.values():
            if c.is_active:
                code_text = f"{c.schema_name}.{c.table_name}" if c.schema_name else c.table_name
                candidates.append(
                    (
                        "table_catalog",
                        c.id,
                        c.display_name or code_text,
                        code_text,
                        c.domain_id,
                        c.dataset_id,
                    )
                )

        for et, eid, name, code, dom_id, ds_id in candidates:
            if (et, eid) in seen_active_keys:
                continue
            if domain_id is not None and dom_id != domain_id:
                continue
            if entity_type and et != entity_type:
                continue
            status_summary["unindexed"] = status_summary.get("unindexed", 0) + 1
            entries.append(
                {
                    "id": f"unindexed:{et}:{eid}",
                    "entity_type": et,
                    "entity_id": str(eid),
                    "entity_name": name,
                    "entity_code": code,
                    "domain_id": str(dom_id) if dom_id else None,
                    "domain_name": (domains[dom_id].name if dom_id and dom_id in domains else None),
                    "dataset_id": str(ds_id) if ds_id else None,
                    "provider": profile.provider if profile else "",
                    "model_name": profile.model_name if profile else "",
                    "model_version": profile.model_version if profile else "",
                    "dimension": profile.dimension if profile else 0,
                    "is_current_profile": True,
                    "content_hash": "",
                    "status": "unindexed",
                    "has_vector": False,
                    "vector_dim": 0,
                    "no_egress": False,
                    "is_sensitive": False,
                    "error_code": None,
                    "error_message": None,
                    "indexed_at": None,
                    "updated_at": None,
                }
            )

    if status:
        entries = [e for e in entries if e["status"] == status]

    kw = (search or "").strip().lower()
    if kw:
        entries = [
            e
            for e in entries
            if kw in e["entity_name"].lower()
            or kw in e["entity_code"].lower()
            or kw in e["entity_type"].lower()
            or kw in (e["error_code"] or "").lower()
            or kw in (e["content_hash"] or "").lower()
        ]

    total = len(entries)
    sliced = entries[offset : offset + limit]
    return {
        "total": total,
        "status_summary": status_summary,
        "items": sliced,
    }
