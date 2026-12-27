"""Hybrid semantic retrieval with independent text + vector dual-channel Top-K fusion."""

from __future__ import annotations

import logging
import math
import re
import uuid
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.semantic import BusinessRule, Dataset, Dimension, Domain, GoldenSQL, Metric
from app.modules.semantic.schemas import (
    SearchEntityType,
    SemanticSearchHit,
    SemanticSearchRequest,
    SemanticSearchResponse,
)

logger = logging.getLogger("app.semantic.retrieval")

_DEFAULT_ENTITY_TYPES: tuple[SearchEntityType, ...] = (
    "dataset",
    "metric",
    "dimension",
    "business_rule",
    "golden_sql",
)

_TOKEN_RE = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]+", re.IGNORECASE)
_MIN_SCORE = 0.15


def _normalize(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())


def _trigrams(s: str) -> set[str]:
    norm = _normalize(s)
    if not norm:
        return set()
    padded = f"  {norm} "
    if len(padded) < 3:
        return {padded}
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


def trigram_similarity(query: str, text_val: str) -> float:
    """Portable Dice/Jaccard-like trigram similarity matching pg_trgm intuition."""
    q_tri = _trigrams(query)
    t_tri = _trigrams(text_val)
    if not q_tri or not t_tri:
        return 0.0
    inter = len(q_tri & t_tri)
    if inter == 0:
        return 0.0
    coverage = inter / len(q_tri)
    jaccard = inter / len(q_tri | t_tri)
    return 0.65 * coverage + 0.35 * jaccard


def _keyword_score(query: str, primary: str, extras: list[str]) -> float:
    score, _, _ = _keyword_score_detail(query, primary, extras)
    return score


def _bigrams(s: str) -> set[str]:
    cleaned = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", _normalize(s))
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


def _keyword_score_detail(
    query: str, primary: str, extras: list[str]
) -> tuple[float, str, list[str]]:
    """Return (score, match_reason, matched_terms) without inflating missing evidence."""
    q = _normalize(query)
    if not q:
        return 0.0, "empty_query", []
    p = _normalize(primary)
    score = 0.0
    reason = "none"
    matched_terms: list[str] = []

    if q == p:
        return 1.0, "exact_primary", [primary[:48]]
    if q in p:
        score = max(score, 0.85)
        reason = "query_in_primary"
        matched_terms.append(primary[:48])
    elif len(p) >= 2 and p in q:
        score = max(score, 0.72)
        reason = "primary_in_query"
        matched_terms.append(primary[:48])

    for ex in extras:
        en = _normalize(ex)
        if not en:
            continue
        if q == en:
            return 0.96, "exact_alias", [ex[:48]]
        if q in en:
            if score < 0.78:
                score = 0.78
                reason = "query_in_alias"
            if ex[:48] not in matched_terms and len(matched_terms) < 5:
                matched_terms.append(ex[:48])
        elif len(en) >= 2 and en in q:
            if score < 0.62:
                score = 0.62
                reason = "alias_in_query"
            if ex[:48] not in matched_terms and len(matched_terms) < 5:
                matched_terms.append(ex[:48])

    q_tokens = _TOKEN_RE.findall(q)
    if q_tokens:
        joined = " ".join([p, *(_normalize(e) for e in extras if e)])
        hit_tokens = [tok for tok in q_tokens if tok in joined]
        if hit_tokens:
            tok_score = 0.55 * (len(hit_tokens) / len(q_tokens))
            if tok_score > score:
                score = tok_score
                reason = "token_overlap"
            for tok in hit_tokens:
                if tok[:48] not in matched_terms and len(matched_terms) < 5:
                    matched_terms.append(tok[:48])

    # Cautious character-bigram recall for Chinese composite phrases (e.g. "案件数" vs "案件总数").
    # Weighted strictly below exact/substring matches to avoid inflating noisy hits.
    q_bi = _bigrams(q)
    if q_bi:
        for cand_raw in [primary, *extras]:
            c_bi = _bigrams(cand_raw)
            if not c_bi:
                continue
            inter = len(q_bi & c_bi)
            if inter == 0:
                continue
            # Require >=2 overlapping bigrams and strong candidate coverage so a stray 2-char
            # token never inflates unrelated queries.
            cand_cov = inter / len(c_bi)
            q_cov = inter / len(q_bi)
            if inter >= 2 and cand_cov >= 0.45:
                bi_score = min(0.58, 0.48 * cand_cov + 0.18 * q_cov)
                if bi_score > score:
                    score = bi_score
                    reason = "bigram_overlap"
                if cand_raw[:48] not in matched_terms and len(matched_terms) < 5:
                    matched_terms.append(cand_raw[:48])

    tri_best = trigram_similarity(q, p)
    tri_term = primary
    for ex in extras:
        if ex:
            t_val = trigram_similarity(q, ex)
            if t_val > tri_best:
                tri_best = t_val
                tri_term = ex
    tri_weighted = tri_best * 0.9
    if tri_weighted > score:
        score = tri_weighted
        reason = "trigram"
        if tri_term and tri_term[:48] not in matched_terms and len(matched_terms) < 5:
            matched_terms.append(tri_term[:48])

    return score, reason, matched_terms


def _has_vec(value: Any) -> bool:
    """Explicit non-empty check safe for numpy.ndarray returned by pgvector."""
    return value is not None and len(value) > 0


def cosine_similarity(a: Any, b: Any) -> float:
    """Safe cosine similarity in [0, 1] range (clamping negatives to 0)."""
    if not _has_vec(a) or not _has_vec(b) or len(a) != len(b):
        return 0.0
    dot = sum(float(x) * float(y) for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(float(x) * float(x) for x in a))
    nb = math.sqrt(sum(float(y) * float(y) for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(0.0, dot / (na * nb))


def _combine_scores(text_score: float, vec_score: float, *, has_vec: bool) -> tuple[float, str]:
    if not has_vec:
        return round(text_score, 4), "trgm_fallback"
    if text_score > 0 and vec_score > 0:
        return round(0.55 * text_score + 0.45 * vec_score, 4), "hybrid"
    if vec_score > 0:
        return round(vec_score, 4), "vector"
    return round(text_score, 4), "trgm"


def _fuse_dual_channels(
    candidates: list[tuple[float, float, bool, SemanticSearchHit]],
    channel_k: int,
) -> list[SemanticSearchHit]:
    """Select independent Top-K from text and vector channels, union, then fuse & re-rank.

    Ensures a high-vector / zero-lexical hit is NEVER dropped by text pre-truncation.
    """
    if not candidates:
        return []
    text_top = sorted(
        (c for c in candidates if c[0] > 0),
        key=lambda c: c[0],
        reverse=True,
    )[:channel_k]
    vec_top = sorted(
        (c for c in candidates if c[2] and c[1] > 0),
        key=lambda c: c[1],
        reverse=True,
    )[:channel_k]

    merged_by_key: dict[tuple[str, uuid.UUID], tuple[float, float, bool, SemanticSearchHit]] = {}
    for entry in (*text_top, *vec_top):
        key = (entry[3].entity_type, entry[3].id)
        merged_by_key[key] = entry

    ranked: list[SemanticSearchHit] = []
    for text_score, vec_score, has_vec, hit in merged_by_key.values():
        score, src = _combine_scores(text_score, vec_score, has_vec=has_vec)
        cert_boost = 0.0
        if (
            hit.entity_type == "metric"
            and hit.metadata.get("status") == "certified"
            and score >= _MIN_SCORE
        ):
            cert_boost = 0.02
            score = min(1.0, round(score + cert_boost, 4))
        if score >= _MIN_SCORE:
            prefix = "pg_" if hit.match_source.startswith("pg_") else ""
            meta = dict(hit.metadata)
            meta["text_score"] = round(text_score, 4)
            if has_vec:
                meta["vec_score"] = round(vec_score, 4)
            if cert_boost > 0:
                meta["certified_boost"] = cert_boost
            ranked.append(
                hit.model_copy(
                    update={"score": score, "match_source": f"{prefix}{src}", "metadata": meta}
                )
            )
    ranked.sort(key=lambda h: h.score, reverse=True)
    return ranked


def _dataset_column_extras(ds: Dataset) -> list[str]:
    extras: list[str] = []
    for col in ds.columns_json or []:
        if not isinstance(col, dict):
            continue
        name = str(col.get("name") or "").strip()
        comment = str(col.get("comment") or col.get("description") or "").strip()
        if name:
            extras.append(name)
        if comment:
            extras.append(comment)
    return extras[:60]


def _bump_stat(stats: dict[str, int] | None, key: str) -> None:
    if stats is not None:
        stats[key] = stats.get(key, 0) + 1


async def _detect_pg_capabilities(session: AsyncSession) -> tuple[bool, bool, bool]:
    """Return (is_postgres, has_pg_trgm, has_pgvector)."""
    bind = session.get_bind()
    if bind.dialect.name != "postgresql":
        return False, False, False
    try:
        rows: list[Any] = list(
            (
                await session.execute(
                    text("SELECT extname FROM pg_extension WHERE extname IN ('pg_trgm', 'vector')")
                )
            )
            .scalars()
            .all()
        )
        exts = {str(r).lower() for r in rows}
        return True, "pg_trgm" in exts, "vector" in exts
    except Exception:
        return True, False, False


async def hybrid_search(
    session: AsyncSession,
    req: SemanticSearchRequest,
    *,
    allowed_domain_ids: set[uuid.UUID] | None,
    datasource_id: uuid.UUID | None = None,
    allowed_datasource_ids: set[uuid.UUID] | None = None,
    per_type_limits: dict[SearchEntityType, int] | None = None,
    filter_stats: dict[str, int] | None = None,
) -> SemanticSearchResponse:
    """Run hybrid semantic search scoped strictly to caller's allowed domains & datasources."""
    if allowed_domain_ids is not None and not allowed_domain_ids:
        return SemanticSearchResponse(query=req.query, backend="empty_scope", hits=[], total=0)
    if (
        req.domain_id is not None
        and allowed_domain_ids is not None
        and req.domain_id not in allowed_domain_ids
    ):
        return SemanticSearchResponse(query=req.query, backend="empty_scope", hits=[], total=0)
    if allowed_datasource_ids is not None and not allowed_datasource_ids:
        return SemanticSearchResponse(query=req.query, backend="empty_scope", hits=[], total=0)
    if (
        datasource_id is not None
        and allowed_datasource_ids is not None
        and datasource_id not in allowed_datasource_ids
    ):
        return SemanticSearchResponse(query=req.query, backend="empty_scope", hits=[], total=0)

    is_pg, has_trgm, has_vector = await _detect_pg_capabilities(session)
    entity_types = set(req.entity_types or _DEFAULT_ENTITY_TYPES)

    if is_pg and (has_trgm or has_vector):
        try:
            hits = await _search_postgres(
                session,
                req,
                allowed_domain_ids=allowed_domain_ids,
                datasource_id=datasource_id,
                allowed_datasource_ids=allowed_datasource_ids,
                entity_types=entity_types,
                has_trgm=has_trgm,
                has_vector=has_vector,
                per_type_limits=per_type_limits,
                filter_stats=filter_stats,
            )
            backend = (
                "pg_hybrid"
                if (has_trgm and has_vector)
                else ("pg_trgm" if has_trgm else "pgvector")
            )
            return SemanticSearchResponse(
                query=req.query, backend=backend, hits=hits, total=len(hits)
            )
        except Exception as exc:
            logger.warning("PG hybrid search fell back to Python scoring: %s", type(exc).__name__)

    hits = await _search_portable(
        session,
        req,
        allowed_domain_ids=allowed_domain_ids,
        datasource_id=datasource_id,
        allowed_datasource_ids=allowed_datasource_ids,
        entity_types=entity_types,
        per_type_limits=per_type_limits,
        filter_stats=filter_stats,
    )
    return SemanticSearchResponse(
        query=req.query,
        backend="portable_fallback",
        hits=hits,
        total=len(hits),
    )


async def _pg_dual_channel_datasets(
    session: AsyncSession,
    req: SemanticSearchRequest,
    *,
    allowed_domain_ids: set[uuid.UUID] | None,
    active_domain_ids: set[uuid.UUID],
    dom_no_egress: dict[uuid.UUID, bool],
    datasource_id: uuid.UUID | None,
    allowed_datasource_ids: set[uuid.UUID] | None,
    has_trgm: bool,
    has_vector: bool,
    channel_k: int,
) -> list[SemanticSearchHit]:
    q = req.query.strip()
    use_vec = has_vector and _has_vec(req.query_embedding)
    q_vec = req.query_embedding if use_vec else None

    def _base_filter(stmt: Any) -> Any:
        stmt = stmt.where(Dataset.is_active.is_(True))
        if active_domain_ids:
            stmt = stmt.where(Dataset.domain_id.in_(active_domain_ids))
        if allowed_domain_ids is not None:
            stmt = stmt.where(Dataset.domain_id.in_(allowed_domain_ids))
        if req.domain_id is not None:
            stmt = stmt.where(Dataset.domain_id == req.domain_id)
        if req.dataset_id is not None:
            stmt = stmt.where(Dataset.id == req.dataset_id)
        if datasource_id is not None:
            stmt = stmt.where(Dataset.datasource_id == datasource_id)
        if allowed_datasource_ids is not None:
            stmt = stmt.where(Dataset.datasource_id.in_(allowed_datasource_ids))
        return stmt

    if not active_domain_ids:
        return []

    collected: dict[uuid.UUID, tuple[Dataset, float, float, str, list[str]]] = {}

    # Channel 1: pg_trgm Top-K
    if has_trgm:
        sim_expr = func.greatest(
            func.similarity(Dataset.name, q),
            func.similarity(Dataset.code, q),
            func.similarity(Dataset.description, q),
        )
        trgm_stmt = (
            _base_filter(select(Dataset, sim_expr.label("sim")))
            .order_by(sim_expr.desc())
            .limit(channel_k)
        )
        for row in (await session.execute(trgm_stmt)).all():
            ds: Dataset = row[0]
            sim = float(row[1] or 0.0)
            kw_score, kw_reason, kw_terms = _keyword_score_detail(
                q,
                ds.name,
                [ds.code, ds.description, ds.source_table, *_dataset_column_extras(ds)],
            )
            t_score = max(sim, kw_score)
            m_reason = kw_reason if kw_score >= sim else "pg_trgm"
            collected[ds.id] = (ds, t_score, 0.0, m_reason, kw_terms)

    # Channel 2: pgvector cosine Top-K (INDEPENDENT of text channel!)
    if q_vec is not None and len(q_vec) == 1536:
        dist_expr = Dataset.embedding.cosine_distance(q_vec)
        vec_stmt = (
            _base_filter(select(Dataset, dist_expr.label("dist")))
            .where(Dataset.embedding.is_not(None))
            .order_by(dist_expr.asc())
            .limit(channel_k)
        )
        for row in (await session.execute(vec_stmt)).all():
            ds_v: Dataset = row[0]
            v_score = max(0.0, 1.0 - float(row[1] or 1.0))
            prev = collected.get(ds_v.id)
            if prev is not None:
                t_val, m_reason, kw_terms = prev[1], prev[3], prev[4]
            else:
                t_val, m_reason, kw_terms = _keyword_score_detail(
                    q,
                    ds_v.name,
                    [
                        ds_v.code,
                        ds_v.description,
                        ds_v.source_table,
                        *_dataset_column_extras(ds_v),
                    ],
                )
            collected[ds_v.id] = (ds_v, t_val, v_score, m_reason, kw_terms)

    candidates: list[tuple[float, float, bool, SemanticSearchHit]] = []
    for ds_item, t_score, v_score, m_reason, kw_terms in collected.values():
        if q_vec is not None and v_score == 0.0 and _has_vec(ds_item.embedding):
            v_score = cosine_similarity(q_vec, ds_item.embedding)
        hit = SemanticSearchHit(
            entity_type="dataset",
            id=ds_item.id,
            domain_id=ds_item.domain_id,
            dataset_id=ds_item.id,
            code=ds_item.code,
            name=ds_item.name,
            score=0.0,
            match_source="pg_trgm" if has_trgm else "trgm",
            snippet=ds_item.description or ds_item.source_table,
            no_egress=bool(ds_item.no_egress or dom_no_egress.get(ds_item.domain_id, False)),
            metadata={
                "source_table": ds_item.source_table,
                "default_time_column": ds_item.default_time_column,
                "datasource_id": str(ds_item.datasource_id),
                "match_reason": m_reason,
                "matched_terms": kw_terms,
            },
        )
        candidates.append((t_score, v_score, _has_vec(q_vec) and _has_vec(ds_item.embedding), hit))
    return _fuse_dual_channels(candidates, channel_k)


async def _search_postgres(
    session: AsyncSession,
    req: SemanticSearchRequest,
    *,
    allowed_domain_ids: set[uuid.UUID] | None,
    datasource_id: uuid.UUID | None,
    allowed_datasource_ids: set[uuid.UUID] | None,
    entity_types: set[SearchEntityType],
    has_trgm: bool,
    has_vector: bool,
    per_type_limits: dict[SearchEntityType, int] | None = None,
    filter_stats: dict[str, int] | None = None,
) -> list[SemanticSearchHit]:
    """Use independent PostgreSQL pg_trgm + pgvector channels fused globally."""
    hits: list[SemanticSearchHit] = []
    channel_k = max(
        req.top_k * 3,
        max(per_type_limits.values()) * 2 if per_type_limits else 0,
        20,
    )

    dom_rows = (await session.execute(select(Domain))).scalars().all()
    dom_no_egress = {d.id: bool(d.no_egress) for d in dom_rows}
    active_domain_ids = {d.id for d in dom_rows if d.is_active}

    if "dataset" in entity_types:
        ds_hits = await _pg_dual_channel_datasets(
            session,
            req,
            allowed_domain_ids=allowed_domain_ids,
            active_domain_ids=active_domain_ids,
            dom_no_egress=dom_no_egress,
            datasource_id=datasource_id,
            allowed_datasource_ids=allowed_datasource_ids,
            has_trgm=has_trgm,
            has_vector=has_vector,
            channel_k=channel_k,
        )
        if per_type_limits and "dataset" in per_type_limits:
            ds_hits = ds_hits[: per_type_limits["dataset"]]
        hits.extend(ds_hits)

    # Metrics, dimensions, rules, golden_sqls run dual-channel fusion over all authorized rows
    # (preserving synonyms_json, variants_json, tags_json, and vector-only candidates).
    remaining_types = entity_types - {"dataset"}
    if remaining_types:
        extra_hits = await _search_portable(
            session,
            req.model_copy(update={"top_k": channel_k}),
            allowed_domain_ids=allowed_domain_ids,
            datasource_id=datasource_id,
            allowed_datasource_ids=allowed_datasource_ids,
            entity_types=remaining_types,
            source_prefix="pg_" if has_trgm else "",
            per_type_limits=per_type_limits,
            filter_stats=filter_stats,
        )
        hits.extend(extra_hits)

    hits.sort(key=lambda h: h.score, reverse=True)
    if per_type_limits is not None:
        return hits
    return hits[: req.top_k]


async def _search_portable(
    session: AsyncSession,
    req: SemanticSearchRequest,
    *,
    allowed_domain_ids: set[uuid.UUID] | None,
    datasource_id: uuid.UUID | None = None,
    allowed_datasource_ids: set[uuid.UUID] | None = None,
    entity_types: set[SearchEntityType],
    source_prefix: str = "",
    per_type_limits: dict[SearchEntityType, int] | None = None,
    filter_stats: dict[str, int] | None = None,
) -> list[SemanticSearchHit]:
    """Portable dual-channel trigram + cosine vector fusion for SQLite/tests/fallback."""
    candidates: list[tuple[float, float, bool, SemanticSearchHit]] = []
    channel_k = max(
        req.top_k * 3,
        max(per_type_limits.values()) * 2 if per_type_limits else 0,
        20,
    )
    q = req.query.strip()
    q_vec = req.query_embedding

    domains = {d.id: d for d in (await session.execute(select(Domain))).scalars().all()}
    datasets = {d.id: d for d in (await session.execute(select(Dataset))).scalars().all()}

    def _allowed_domain(did: uuid.UUID) -> bool:
        dom = domains.get(did)
        if dom is None or not dom.is_active:
            _bump_stat(filter_stats, "inactive_domain")
            return False
        if allowed_domain_ids is not None and did not in allowed_domain_ids:
            _bump_stat(filter_stats, "unauthorized_domain")
            return False
        if req.domain_id is not None and did != req.domain_id:
            _bump_stat(filter_stats, "domain_mismatch")
            return False
        return True

    def _allowed_dataset(ds: Dataset) -> bool:
        if not ds.is_active:
            _bump_stat(filter_stats, "inactive_dataset")
            return False
        if not _allowed_domain(ds.domain_id):
            return False
        if datasource_id is not None and ds.datasource_id != datasource_id:
            _bump_stat(filter_stats, "datasource_mismatch")
            return False
        if allowed_datasource_ids is not None and ds.datasource_id not in allowed_datasource_ids:
            _bump_stat(filter_stats, "inaccessible_datasource")
            return False
        return not (req.dataset_id is not None and ds.id != req.dataset_id)

    if "dataset" in entity_types:
        for ds in datasets.values():
            if not _allowed_dataset(ds):
                continue
            t_score, m_reason, m_terms = _keyword_score_detail(
                q,
                ds.name,
                [ds.code, ds.description, ds.source_table, *_dataset_column_extras(ds)],
            )
            v_score = cosine_similarity(q_vec, ds.embedding) if _has_vec(q_vec) else 0.0
            dom = domains.get(ds.domain_id)
            hit = SemanticSearchHit(
                entity_type="dataset",
                id=ds.id,
                domain_id=ds.domain_id,
                dataset_id=ds.id,
                code=ds.code,
                name=ds.name,
                score=0.0,
                match_source=f"{source_prefix}trgm_fallback",
                snippet=ds.description or ds.source_table,
                no_egress=bool(ds.no_egress or (dom.no_egress if dom else False)),
                metadata={
                    "source_table": ds.source_table,
                    "default_time_column": ds.default_time_column,
                    "datasource_id": str(ds.datasource_id),
                    "match_reason": m_reason,
                    "matched_terms": m_terms,
                },
            )
            candidates.append((t_score, v_score, _has_vec(q_vec) and _has_vec(ds.embedding), hit))

    if "metric" in entity_types:
        metrics = (
            (await session.execute(select(Metric).where(Metric.is_active.is_(True))))
            .scalars()
            .all()
        )
        for m in metrics:
            if m.compute_mode == "python" and m.status != "certified":
                continue
            m_ds = datasets.get(m.dataset_id)
            if m_ds is None or not _allowed_dataset(m_ds):
                continue
            extras = [m.code, m.description, m.expression_sql, *(m.synonyms_json or [])]
            m_meta = m.metadata_json or {}
            if isinstance(m_meta.get("aliases"), list):
                extras.extend(str(a) for a in m_meta["aliases"])
            t_score, m_reason, m_terms = _keyword_score_detail(q, m.name, extras)
            v_score = cosine_similarity(q_vec, m.embedding) if _has_vec(q_vec) else 0.0
            dom = domains.get(m_ds.domain_id)
            hit = SemanticSearchHit(
                entity_type="metric",
                id=m.id,
                domain_id=m_ds.domain_id,
                dataset_id=m_ds.id,
                code=m.code,
                name=m.name,
                score=0.0,
                match_source=f"{source_prefix}trgm_fallback",
                snippet=("[防出网口径]" if m.no_egress else (m.description or m.expression_sql)),
                no_egress=bool(m.no_egress or m_ds.no_egress or (dom.no_egress if dom else False)),
                metadata={
                    "status": m.status,
                    "version": m.version,
                    "unit": m.unit,
                    "expression_sql": None if m.no_egress else m.expression_sql,
                    "compute_mode": m.compute_mode,
                    "match_reason": m_reason,
                    "matched_terms": m_terms,
                },
            )
            candidates.append((t_score, v_score, _has_vec(q_vec) and _has_vec(m.embedding), hit))

    if "dimension" in entity_types:
        dims = (
            (await session.execute(select(Dimension).where(Dimension.is_active.is_(True))))
            .scalars()
            .all()
        )
        for dim in dims:
            dim_ds = datasets.get(dim.dataset_id)
            if dim_ds is None or not _allowed_dataset(dim_ds):
                continue
            sensitive_dim = bool(dim.is_sensitive or dim.no_egress)
            extras = [
                dim.code,
                dim.description,
                dim.column_expr,
                *(dim.synonyms_json or []),
                *([] if sensitive_dim else (dim.enum_values_json or [])),
            ]
            t_score, m_reason, m_terms = _keyword_score_detail(q, dim.name, extras)
            dom = domains.get(dim_ds.domain_id)
            hit = SemanticSearchHit(
                entity_type="dimension",
                id=dim.id,
                domain_id=dim_ds.domain_id,
                dataset_id=dim_ds.id,
                code=dim.code,
                name=dim.name,
                score=0.0,
                match_source=f"{source_prefix}trgm_fallback",
                snippet=(
                    "[敏感维度已脱敏]" if sensitive_dim else (dim.description or dim.column_expr)
                ),
                no_egress=bool(
                    dim.no_egress
                    or dim.is_sensitive
                    or dim_ds.no_egress
                    or (dom.no_egress if dom else False)
                ),
                metadata={
                    "column_expr": None if sensitive_dim else dim.column_expr,
                    "is_time_dimension": dim.is_time_dimension,
                    "value_mode": dim.value_mode,
                    "default_time_granularity": dim.default_time_granularity,
                    "allowed_granularities": list(dim.allowed_granularities_json or []),
                    "is_sensitive": dim.is_sensitive,
                    "match_reason": m_reason,
                    "matched_terms": [] if sensitive_dim else m_terms,
                },
            )
            candidates.append((t_score, 0.0, False, hit))

    if "business_rule" in entity_types:
        rules = (
            (await session.execute(select(BusinessRule).where(BusinessRule.is_active.is_(True))))
            .scalars()
            .all()
        )
        for rule in rules:
            if not _allowed_domain(rule.domain_id):
                continue
            r_ds = datasets.get(rule.dataset_id) if rule.dataset_id else None
            if rule.dataset_id is not None:
                if r_ds is None or not _allowed_dataset(r_ds):
                    continue
            elif req.dataset_id is not None and (
                req.dataset_id not in datasets or not _allowed_dataset(datasets[req.dataset_id])
            ):
                # Domain-wide rule only matches when dataset_id isn't restricting to another DS
                continue
            extras = [
                rule.code or "",
                rule.rule_text,
                rule.sql_expr or "",
                *(rule.triggers_json or []),
            ]
            t_score, m_reason, m_terms = _keyword_score_detail(q, rule.title, extras)
            dom = domains.get(rule.domain_id)
            hit = SemanticSearchHit(
                entity_type="business_rule",
                id=rule.id,
                domain_id=rule.domain_id,
                dataset_id=rule.dataset_id,
                code=rule.code,
                name=rule.title,
                score=0.0,
                match_source=f"{source_prefix}trgm_fallback",
                snippet=rule.rule_text,
                no_egress=bool(
                    (r_ds.no_egress if r_ds else False) or (dom.no_egress if dom else False)
                ),
                metadata={
                    "rule_type": rule.rule_type,
                    "priority": rule.priority,
                    "sql_expr": rule.sql_expr,
                    "scope": "dataset" if rule.dataset_id else "domain",
                    "match_reason": m_reason,
                    "matched_terms": m_terms,
                },
            )
            candidates.append((t_score, 0.0, False, hit))

    if "golden_sql" in entity_types:
        g_stmt = select(GoldenSQL)
        if not req.include_unverified:
            g_stmt = g_stmt.where(GoldenSQL.is_verified.is_(True))
        golden_rows = (await session.execute(g_stmt)).scalars().all()
        for g in golden_rows:
            g_ds = datasets.get(g.dataset_id)
            if g_ds is None or not _allowed_dataset(g_ds):
                continue
            extras = [
                g.code or "",
                *(g.variants_json or []),
                *(g.tags_json or []),
                *(g.metric_codes_json or []),
            ]
            t_score, m_reason, m_terms = _keyword_score_detail(q, g.question, extras)
            v_score = cosine_similarity(q_vec, g.embedding) if _has_vec(q_vec) else 0.0
            dom = domains.get(g_ds.domain_id)
            g_meta: dict[str, Any] = {
                "dialect": g.dialect,
                "is_verified": g.is_verified,
                "status": g.status,
                "has_spec_json": isinstance(g.spec_json, dict) and bool(g.spec_json),
                "sql_text": g.sql_text,
                "metric_codes": list(g.metric_codes_json or []),
                "hit_count": g.hit_count,
                "match_reason": m_reason,
                "matched_terms": m_terms,
            }
            hit = SemanticSearchHit(
                entity_type="golden_sql",
                id=g.id,
                domain_id=g_ds.domain_id,
                dataset_id=g_ds.id,
                code=g.code,
                name=g.question,
                score=0.0,
                match_source=f"{source_prefix}trgm_fallback",
                snippet=g.sql_text[:180],
                no_egress=bool(g_ds.no_egress or (dom.no_egress if dom else False)),
                metadata=g_meta,
            )
            candidates.append((t_score, v_score, _has_vec(q_vec) and _has_vec(g.embedding), hit))

    if per_type_limits is not None:
        # Independent per-type Top-K recall prevents one entity type crowding out others
        grouped: dict[SearchEntityType, list[tuple[float, float, bool, SemanticSearchHit]]] = {}
        for entry in candidates:
            grouped.setdefault(entry[3].entity_type, []).append(entry)
        result: list[SemanticSearchHit] = []
        for etype, entries in grouped.items():
            limit = per_type_limits.get(etype, req.top_k)
            fused_type = _fuse_dual_channels(entries, max(limit * 2, 20))
            result.extend(fused_type[:limit])
        result.sort(key=lambda h: h.score, reverse=True)
        return result

    fused = _fuse_dual_channels(candidates, channel_k)
    return fused[: req.top_k]
