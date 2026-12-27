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
    q = _normalize(query)
    if not q:
        return 0.0
    p = _normalize(primary)
    score = 0.0
    if q == p:
        return 1.0
    if q in p:
        score = max(score, 0.85)
    elif len(p) >= 2 and p in q:
        score = max(score, 0.72)
    for ex in extras:
        en = _normalize(ex)
        if not en:
            continue
        if q == en:
            return 0.96
        if q in en:
            score = max(score, 0.78)
        elif len(en) >= 2 and en in q:
            score = max(score, 0.62)

    q_tokens = _TOKEN_RE.findall(q)
    if q_tokens:
        joined = " ".join([p, *(_normalize(e) for e in extras if e)])
        hit_count = sum(1 for tok in q_tokens if tok in joined)
        if hit_count:
            score = max(score, 0.55 * (hit_count / len(q_tokens)))

    tri_best = trigram_similarity(q, p)
    for ex in extras:
        if ex:
            tri_best = max(tri_best, trigram_similarity(q, ex))
    return max(score, tri_best * 0.9)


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
        if (
            hit.entity_type == "metric"
            and hit.metadata.get("status") == "certified"
            and score >= _MIN_SCORE
        ):
            score = min(1.0, round(score + 0.02, 4))
        if score >= _MIN_SCORE:
            prefix = "pg_" if hit.match_source.startswith("pg_") else ""
            ranked.append(hit.model_copy(update={"score": score, "match_source": f"{prefix}{src}"}))
    ranked.sort(key=lambda h: h.score, reverse=True)
    return ranked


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
) -> SemanticSearchResponse:
    """Run hybrid semantic search scoped strictly to caller's allowed domains."""
    if allowed_domain_ids is not None and not allowed_domain_ids:
        return SemanticSearchResponse(query=req.query, backend="empty_scope", hits=[], total=0)
    if (
        req.domain_id is not None
        and allowed_domain_ids is not None
        and req.domain_id not in allowed_domain_ids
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
                entity_types=entity_types,
                has_trgm=has_trgm,
                has_vector=has_vector,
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
        entity_types=entity_types,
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
    dom_no_egress: dict[uuid.UUID, bool],
    has_trgm: bool,
    has_vector: bool,
    channel_k: int,
) -> list[SemanticSearchHit]:
    q = req.query.strip()
    use_vec = has_vector and _has_vec(req.query_embedding)
    q_vec = req.query_embedding if use_vec else None

    def _base_filter(stmt: Any) -> Any:
        stmt = stmt.where(Dataset.is_active.is_(True))
        if allowed_domain_ids is not None:
            stmt = stmt.where(Dataset.domain_id.in_(allowed_domain_ids))
        if req.domain_id is not None:
            stmt = stmt.where(Dataset.domain_id == req.domain_id)
        if req.dataset_id is not None:
            stmt = stmt.where(Dataset.id == req.dataset_id)
        return stmt

    collected: dict[uuid.UUID, tuple[Dataset, float, float]] = {}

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
            t_score = max(
                sim,
                _keyword_score(q, ds.name, [ds.code, ds.description, ds.source_table]),
            )
            collected[ds.id] = (ds, t_score, 0.0)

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
            t_val = (
                prev[1]
                if prev is not None
                else _keyword_score(q, ds_v.name, [ds_v.code, ds_v.description, ds_v.source_table])
            )
            collected[ds_v.id] = (ds_v, t_val, v_score)

    candidates: list[tuple[float, float, bool, SemanticSearchHit]] = []
    for ds_item, t_score, v_score in collected.values():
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
            metadata={"source_table": ds_item.source_table},
        )
        candidates.append((t_score, v_score, _has_vec(q_vec) and _has_vec(ds_item.embedding), hit))
    return _fuse_dual_channels(candidates, channel_k)


async def _search_postgres(
    session: AsyncSession,
    req: SemanticSearchRequest,
    *,
    allowed_domain_ids: set[uuid.UUID] | None,
    entity_types: set[SearchEntityType],
    has_trgm: bool,
    has_vector: bool,
) -> list[SemanticSearchHit]:
    """Use independent PostgreSQL pg_trgm + pgvector channels fused globally."""
    hits: list[SemanticSearchHit] = []
    channel_k = max(req.top_k * 3, 20)

    dom_rows = (await session.execute(select(Domain))).scalars().all()
    dom_no_egress = {d.id: bool(d.no_egress) for d in dom_rows}

    if "dataset" in entity_types:
        hits.extend(
            await _pg_dual_channel_datasets(
                session,
                req,
                allowed_domain_ids=allowed_domain_ids,
                dom_no_egress=dom_no_egress,
                has_trgm=has_trgm,
                has_vector=has_vector,
                channel_k=channel_k,
            )
        )

    # Metrics, dimensions, rules, golden_sqls run dual-channel fusion over all authorized rows
    # (preserving synonyms_json, variants_json, tags_json, and vector-only candidates).
    remaining_types = entity_types - {"dataset"}
    if remaining_types:
        extra_hits = await _search_portable(
            session,
            req.model_copy(update={"top_k": channel_k}),
            allowed_domain_ids=allowed_domain_ids,
            entity_types=remaining_types,
            source_prefix="pg_" if has_trgm else "",
        )
        hits.extend(extra_hits)

    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[: req.top_k]


async def _search_portable(
    session: AsyncSession,
    req: SemanticSearchRequest,
    *,
    allowed_domain_ids: set[uuid.UUID] | None,
    entity_types: set[SearchEntityType],
    source_prefix: str = "",
) -> list[SemanticSearchHit]:
    """Portable dual-channel trigram + cosine vector fusion for SQLite/tests/fallback."""
    candidates: list[tuple[float, float, bool, SemanticSearchHit]] = []
    channel_k = max(req.top_k * 3, 20)
    q = req.query.strip()
    q_vec = req.query_embedding

    domains = {d.id: d for d in (await session.execute(select(Domain))).scalars().all()}
    datasets = {d.id: d for d in (await session.execute(select(Dataset))).scalars().all()}

    def _allowed_domain(did: uuid.UUID) -> bool:
        if allowed_domain_ids is not None and did not in allowed_domain_ids:
            return False
        return not (req.domain_id is not None and did != req.domain_id)

    if "dataset" in entity_types:
        for ds in datasets.values():
            if not ds.is_active or not _allowed_domain(ds.domain_id):
                continue
            if req.dataset_id is not None and ds.id != req.dataset_id:
                continue
            t_score = _keyword_score(q, ds.name, [ds.code, ds.description, ds.source_table])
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
                metadata={"source_table": ds.source_table},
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
            if m_ds is None or not m_ds.is_active or not _allowed_domain(m_ds.domain_id):
                continue
            if req.dataset_id is not None and m_ds.id != req.dataset_id:
                continue
            extras = [m.code, m.description, m.expression_sql, *(m.synonyms_json or [])]
            m_meta = m.metadata_json or {}
            if isinstance(m_meta.get("aliases"), list):
                extras.extend(str(a) for a in m_meta["aliases"])
            t_score = _keyword_score(q, m.name, extras)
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
                snippet=m.description or m.expression_sql,
                no_egress=bool(m.no_egress or m_ds.no_egress or (dom.no_egress if dom else False)),
                metadata={
                    "status": m.status,
                    "version": m.version,
                    "unit": m.unit,
                    "expression_sql": m.expression_sql,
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
            if dim_ds is None or not dim_ds.is_active or not _allowed_domain(dim_ds.domain_id):
                continue
            if req.dataset_id is not None and dim_ds.id != req.dataset_id:
                continue
            extras = [
                dim.code,
                dim.description,
                dim.column_expr,
                *(dim.synonyms_json or []),
                *(dim.enum_values_json or []),
            ]
            t_score = _keyword_score(q, dim.name, extras)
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
                snippet=dim.description or dim.column_expr,
                no_egress=bool(
                    dim.no_egress
                    or dim.is_sensitive
                    or dim_ds.no_egress
                    or (dom.no_egress if dom else False)
                ),
                metadata={
                    "column_expr": dim.column_expr,
                    "is_time_dimension": dim.is_time_dimension,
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
            if req.dataset_id is not None and rule.dataset_id != req.dataset_id:
                continue
            extras = [
                rule.code or "",
                rule.rule_text,
                rule.sql_expr or "",
                *(rule.triggers_json or []),
            ]
            t_score = _keyword_score(q, rule.title, extras)
            dom = domains.get(rule.domain_id)
            r_ds = datasets.get(rule.dataset_id) if rule.dataset_id else None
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
            if g_ds is None or not g_ds.is_active or not _allowed_domain(g_ds.domain_id):
                continue
            if req.dataset_id is not None and g_ds.id != req.dataset_id:
                continue
            extras = [
                g.code or "",
                *(g.variants_json or []),
                *(g.tags_json or []),
                *(g.metric_codes_json or []),
            ]
            t_score = _keyword_score(q, g.question, extras)
            v_score = cosine_similarity(q_vec, g.embedding) if _has_vec(q_vec) else 0.0
            dom = domains.get(g_ds.domain_id)
            g_meta: dict[str, Any] = {
                "dialect": g.dialect,
                "is_verified": g.is_verified,
                "sql_text": g.sql_text,
                "metric_codes": list(g.metric_codes_json or []),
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

    fused = _fuse_dual_channels(candidates, channel_k)
    return fused[: req.top_k]
