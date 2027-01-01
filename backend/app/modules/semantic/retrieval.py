"""Pre-filtered 3-channel hybrid semantic retrieval (keyword + fuzzy + vector) with RRF fusion."""

from __future__ import annotations

import logging
import math
import re
import time
import uuid
from typing import Any

from sqlalchemy import String, column, func, select, text, values
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.logging import redact_text
from app.db.models.semantic import (
    BusinessRule,
    Dataset,
    Dimension,
    Domain,
    GoldenSQL,
    Metric,
    SemanticEmbedding,
    TableCatalogEntry,
)
from app.modules.semantic.embeddings.provider import (
    EmbeddingProvider,
    EmbeddingProviderError,
    resolve_embedding_provider,
)
from app.modules.semantic.schemas import (
    RetrievalChannelDiagnostic,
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

# RRF parameters and channel admission floors (prevents weak noise from inflating rank #1)
RRF_K = 60
RRF_CHANNEL_WEIGHTS: dict[str, float] = {
    "keyword": 1.0,
    "fuzzy": 0.75,
    "vector": 1.0,
}
_CHANNEL_FLOORS: dict[str, float] = {
    "keyword": 0.15,
    "fuzzy": 0.22,
    "vector": 0.28,
}
_INELIGIBLE_GOLDEN_STATUSES = frozenset({"draft", "pending_review", "deprecated", "rejected"})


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


def _bigrams(s: str) -> set[str]:
    cleaned = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", _normalize(s))
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


def _pure_keyword_score_detail(
    query: str, primary: str, extras: list[str]
) -> tuple[float, str, list[str]]:
    """Lexical keyword channel ONLY (exact, substring, token, careful Chinese bigram)."""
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

    q_bi = _bigrams(q)
    if q_bi:
        for cand_raw in [primary, *extras]:
            c_bi = _bigrams(cand_raw)
            if not c_bi:
                continue
            inter = len(q_bi & c_bi)
            if inter == 0:
                continue
            cand_cov = inter / len(c_bi)
            q_cov = inter / len(q_bi)
            if inter >= 2 and cand_cov >= 0.45:
                bi_score = min(0.58, 0.48 * cand_cov + 0.18 * q_cov)
                if bi_score > score:
                    score = bi_score
                    reason = "bigram_overlap"
                if cand_raw[:48] not in matched_terms and len(matched_terms) < 5:
                    matched_terms.append(cand_raw[:48])

    return score, reason, matched_terms


def _fuzzy_score_detail(query: str, primary: str, extras: list[str]) -> tuple[float, str]:
    """Portable trigram fuzzy channel score in [0, 1]."""
    q = _normalize(query)
    if not q:
        return 0.0, ""
    best = trigram_similarity(q, primary)
    best_term = primary
    for ex in extras:
        if ex:
            val = trigram_similarity(q, ex)
            if val > best:
                best = val
                best_term = ex
    return best, best_term[:48]


def _keyword_score_detail(
    query: str, primary: str, extras: list[str]
) -> tuple[float, str, list[str]]:
    """Backward-compatible combined lexical + trigram detail helper used by context_builder."""
    kw_score, reason, terms = _pure_keyword_score_detail(query, primary, extras)
    f_score, f_term = _fuzzy_score_detail(query, primary, extras)
    f_weighted = f_score * 0.9
    if f_weighted > kw_score:
        out_terms = list(terms)
        if f_term and f_term not in out_terms and len(out_terms) < 5:
            out_terms.append(f_term)
        return f_weighted, "trigram", out_terms
    return kw_score, reason, terms


def _keyword_score(query: str, primary: str, extras: list[str]) -> float:
    score, _, _ = _keyword_score_detail(query, primary, extras)
    return score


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


def _business_rerank_adjustment(
    hit: SemanticSearchHit,
    base_score: float,
    *,
    weak_vector_only: bool = False,
) -> tuple[float, list[str]]:
    """Transparent, conservative business reranking after RRF fusion.

    Suppresses certified_metric bonus on weak vector-only hits to prevent score inflation.
    """
    if base_score < _MIN_SCORE:
        return 0.0, []
    delta = 0.0
    reasons: list[str] = []
    if hit.entity_type == "metric":
        st = str(hit.metadata.get("status") or "").casefold()
        if st == "certified":
            if not weak_vector_only:
                delta += 0.04
                reasons.append("certified_metric(+0.04)")
        elif st == "deprecated":
            delta -= 0.12
            reasons.append("deprecated_metric(-0.12)")
    elif hit.entity_type == "golden_sql":
        if hit.metadata.get("is_verified") and hit.metadata.get("has_spec_json"):
            delta += 0.03
            reasons.append("verified_spec_golden(+0.03)")
        hit_cnt = int(hit.metadata.get("hit_count") or 0)
        if hit_cnt > 0:
            pop = round(min(0.02, 0.005 * hit_cnt), 4)
            delta += pop
            reasons.append(f"popular_golden(+{pop:.3f})")
    elif hit.entity_type == "business_rule":
        rtype = str(hit.metadata.get("rule_type") or "")
        prio = int(hit.metadata.get("priority") or 100)
        if rtype == "default_filter" or prio <= 10:
            delta += 0.03
            reasons.append("mandatory_rule(+0.03)")
    return round(delta, 4), reasons


def _fuse_three_channels_rrf(
    entries: list[tuple[float, float, float, bool, SemanticSearchHit]],
    *,
    channel_k: int,
    vector_active: bool,
    vector_profile_meta: dict[str, Any] | None = None,
    source_prefix: str = "",
    floors: dict[str, float] | None = None,
    reliable_vector_threshold: float = 0.62,
) -> tuple[list[SemanticSearchHit], dict[str, int]]:
    """Independent per-channel Top-K -> RRF deduplication -> calibrated fusion -> biz rerank.

    Entries tuple: (keyword_score, fuzzy_score, vector_score, has_vec, hit).
    Guarantees a high-vector / zero-lexical hit is NEVER dropped by lexical pre-truncation.
    """
    eff_floors = floors or _CHANNEL_FLOORS
    stats = {
        "keyword_top": 0,
        "fuzzy_top": 0,
        "vector_top": 0,
        "pre_dedup": 0,
        "post_dedup": 0,
        "reranked_count": 0,
    }
    if not entries:
        return [], stats

    kw_top = sorted(
        (e for e in entries if e[0] >= eff_floors["keyword"]),
        key=lambda e: e[0],
        reverse=True,
    )[:channel_k]
    fz_top = sorted(
        (e for e in entries if e[1] >= eff_floors["fuzzy"]),
        key=lambda e: e[1],
        reverse=True,
    )[:channel_k]
    vec_top = (
        sorted(
            (e for e in entries if e[3] and e[2] >= eff_floors["vector"]),
            key=lambda e: e[2],
            reverse=True,
        )[:channel_k]
        if vector_active
        else []
    )

    stats["keyword_top"] = len(kw_top)
    stats["fuzzy_top"] = len(fz_top)
    stats["vector_top"] = len(vec_top)
    stats["pre_dedup"] = len(kw_top) + len(fz_top) + len(vec_top)

    kw_ranks: dict[tuple[str, uuid.UUID], int] = {
        (e[4].entity_type, e[4].id): rank for rank, e in enumerate(kw_top, start=1)
    }
    fz_ranks: dict[tuple[str, uuid.UUID], int] = {
        (e[4].entity_type, e[4].id): rank for rank, e in enumerate(fz_top, start=1)
    }
    vec_ranks: dict[tuple[str, uuid.UUID], int] = {
        (e[4].entity_type, e[4].id): rank for rank, e in enumerate(vec_top, start=1)
    }

    merged: dict[tuple[str, uuid.UUID], tuple[float, float, float, bool, SemanticSearchHit]] = {}
    for e in (*kw_top, *fz_top, *vec_top):
        key = (e[4].entity_type, e[4].id)
        prev = merged.get(key)
        if prev is None:
            merged[key] = e
        else:
            merged[key] = (
                max(prev[0], e[0]),
                max(prev[1], e[1]),
                max(prev[2], e[2]),
                prev[3] or e[3],
                prev[4],
            )
    stats["post_dedup"] = len(merged)

    active_channels = ["keyword", "fuzzy"] + (["vector"] if vector_active else [])
    max_active_rrf = sum(RRF_CHANNEL_WEIGHTS[c] / (RRF_K + 1) for c in active_channels)

    ranked: list[SemanticSearchHit] = []
    for key_m, (kw_s, fz_s, vec_s, has_vec, hit) in merged.items():
        ranks: dict[str, int] = {}
        contribs: dict[str, float] = {}
        rrf_raw = 0.0
        if key_m in kw_ranks:
            ranks["keyword"] = kw_ranks[key_m]
            c_val = RRF_CHANNEL_WEIGHTS["keyword"] / (RRF_K + kw_ranks[key_m])
            contribs["keyword"] = round(c_val, 6)
            rrf_raw += c_val
        if key_m in fz_ranks:
            ranks["fuzzy"] = fz_ranks[key_m]
            c_val = RRF_CHANNEL_WEIGHTS["fuzzy"] / (RRF_K + fz_ranks[key_m])
            contribs["fuzzy"] = round(c_val, 6)
            rrf_raw += c_val
        if key_m in vec_ranks:
            ranks["vector"] = vec_ranks[key_m]
            c_val = RRF_CHANNEL_WEIGHTS["vector"] / (RRF_K + vec_ranks[key_m])
            contribs["vector"] = round(c_val, 6)
            rrf_raw += c_val

        rrf_norm = (rrf_raw / max_active_rrf) if max_active_rrf > 0 else 0.0
        text_peak = max(kw_s, fz_s * 0.9)
        peak_signal = max(text_peak, vec_s if has_vec else 0.0)
        # Preserve calibrated [0, 1] scores for Phase 1 table_selector while rewarding consensus
        fused_base = 0.80 * peak_signal + 0.20 * rrf_norm * min(1.0, peak_signal / 0.50)

        # Backward-compatible match_source naming
        has_text_hit = key_m in kw_ranks or key_m in fz_ranks
        has_vec_hit = key_m in vec_ranks
        weak_vector_only = bool(
            has_vec_hit and not has_text_hit and vec_s < reliable_vector_threshold
        )

        rerank_delta, rerank_reasons = _business_rerank_adjustment(
            hit, fused_base, weak_vector_only=weak_vector_only
        )
        if rerank_delta != 0.0:
            stats["reranked_count"] += 1
        final_score = round(max(0.0, min(1.0, fused_base + rerank_delta)), 4)
        if final_score < _MIN_SCORE:
            continue

        if has_text_hit and has_vec_hit:
            src = "hybrid"
        elif has_vec_hit:
            src = "vector"
        elif not vector_active:
            src = "trgm_fallback"
        elif key_m in kw_ranks:
            src = "keyword"
        else:
            src = "trgm"

        # Preserve match_reason accurately (keep "trigram" for fuzzy-only weak noise filtering)
        existing_reason = str(hit.metadata.get("match_reason") or "none")
        if has_vec_hit and not has_text_hit:
            match_reason = "vector_cosine"
        elif key_m not in kw_ranks and key_m in fz_ranks and not has_vec_hit:
            match_reason = "trigram"
        else:
            match_reason = existing_reason

        meta = dict(hit.metadata)
        meta["match_reason"] = match_reason
        meta["text_score"] = round(text_peak, 4)
        meta["fused_base"] = round(fused_base, 4)
        meta["weak_vector_only"] = weak_vector_only
        meta["channel_scores"] = {
            "keyword": round(kw_s, 4),
            "fuzzy": round(fz_s, 4),
            **({"vector": round(vec_s, 4)} if has_vec else {}),
        }
        meta["channel_ranks"] = ranks
        meta["fusion_method"] = "rrf"
        meta["rrf_score"] = round(rrf_raw, 6)
        meta["rrf_norm"] = round(rrf_norm, 4)
        meta["rrf_contributions"] = contribs
        if has_vec:
            meta["vec_score"] = round(vec_s, 4)
            if vector_profile_meta:
                meta["vector_model"] = vector_profile_meta.get("model_name")
                meta["vector_model_version"] = vector_profile_meta.get("model_version")
                meta["vector_dimension"] = vector_profile_meta.get("dimension")
        if rerank_delta != 0.0:
            meta["rerank_delta"] = rerank_delta
            meta["rerank_reasons"] = rerank_reasons
            if hit.entity_type == "metric" and rerank_delta > 0:
                meta["certified_boost"] = rerank_delta
        elif weak_vector_only and hit.entity_type == "metric":
            meta["rerank_reasons"] = ["weak_vector_no_certified_boost"]

        ranked.append(
            hit.model_copy(
                update={
                    "score": final_score,
                    "match_source": f"{source_prefix}{src}",
                    "metadata": meta,
                }
            )
        )

    ranked.sort(
        key=lambda h: (
            -h.score,
            -float(h.metadata.get("rrf_score") or 0.0),
            h.entity_type,
            h.code or "",
        )
    )
    return ranked, stats


def _safe_column_terms(
    columns: list[dict[str, Any]],
    allowed_cf: set[str],
    denied_cf: set[str],
    complete: bool,
) -> list[str]:
    from app.modules.catalog_policy import safe_text

    terms: list[str] = []
    for col in columns:
        if not isinstance(col, dict):
            continue
        cname = str(col.get("name") or "").strip()
        if not cname or cname.casefold() not in allowed_cf:
            continue
        terms.append(cname)
        comment = safe_text(
            str(col.get("comment") or col.get("description") or ""),
            denied_cf,
            complete,
        )
        if comment:
            terms.append(comment)
    return terms


def _rule_sql_allowed(
    sql_expr: str | None,
    *,
    allowed_cf: set[str],
    denied_cf: set[str],
    dialect: str,
    require_all_in_allowed: bool,
) -> bool:
    if not sql_expr or not sql_expr.strip():
        return True
    import sqlglot
    from sqlglot import exp

    from app.modules.catalog_policy import safe_text
    from app.modules.query_guard.bindings import config_column_key, name_key
    from app.modules.query_guard.errors import QueryGuardError
    from app.modules.query_guard.rules import normalize_dialect

    if denied_cf and not safe_text(sql_expr, denied_cf):
        return False
    norm_dialect = normalize_dialect(dialect)
    try:
        parsed = sqlglot.parse(sql_expr.strip(), read=norm_dialect)
        if len(parsed) != 1 or parsed[0] is None:
            return False
        node = parsed[0]
        if any(n.comments for n in node.walk()):
            return False
        if node.find(
            exp.Table, exp.Query, exp.DDL, exp.DML, exp.Command, exp.Placeholder, exp.Parameter
        ):
            return False
        allowed_keys = {
            config_column_key(name, norm_dialect) for name in allowed_cf if name.strip()
        }
        for col in node.find_all(exp.Column):
            if col.table or col.db or col.catalog:
                return False
            cf = col.name.casefold()
            if cf in denied_cf:
                return False
            if require_all_in_allowed and (
                cf not in allowed_cf
                or (
                    isinstance(col.this, exp.Identifier)
                    and name_key(col.this, norm_dialect) not in allowed_keys
                )
            ):
                return False
        if denied_cf:
            for ident in node.find_all(exp.Identifier):
                if ident.name.casefold() in denied_cf or not safe_text(ident.name, denied_cf):
                    return False
        return True
    except (sqlglot.errors.SqlglotError, QueryGuardError, ValueError, TypeError):
        return False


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


async def _load_profile_vector_scores(
    session: AsyncSession,
    *,
    is_pg: bool,
    has_pgvector: bool,
    model_name: str,
    model_version: str,
    dimension: int,
    q_vec: list[float],
    eligible_ids_by_type: dict[str, set[uuid.UUID]],
    for_external: bool,
    per_type_k: int,
    tenant_id: uuid.UUID | None = None,
) -> dict[tuple[str, uuid.UUID], float]:
    """Query strictly isolated SemanticEmbedding rows by (tenant, model, version, dim) & IDs."""
    scores: dict[tuple[str, uuid.UUID], float] = {}
    if not q_vec or len(q_vec) != dimension:
        return scores

    for etype, allowed_ids in eligible_ids_by_type.items():
        if not allowed_ids:
            continue
        tenant_cond = (SemanticEmbedding.tenant_id == tenant_id,) if tenant_id is not None else ()
        if is_pg and has_pgvector:
            # Materialized CTE guarantees dimension filter runs before pgvector <=> operator
            scoped = (
                select(
                    SemanticEmbedding.entity_type,
                    SemanticEmbedding.entity_id,
                    SemanticEmbedding.embedding,
                )
                .where(
                    *tenant_cond,
                    SemanticEmbedding.model_name == model_name,
                    SemanticEmbedding.model_version == model_version,
                    SemanticEmbedding.dimension == dimension,
                    SemanticEmbedding.status == "ready",
                    SemanticEmbedding.entity_type == etype,
                    SemanticEmbedding.entity_id.in_(allowed_ids),
                    SemanticEmbedding.embedding.is_not(None),
                    *(
                        (
                            SemanticEmbedding.no_egress.is_(False),
                            SemanticEmbedding.is_sensitive.is_(False),
                        )
                        if for_external
                        else ()
                    ),
                )
                .cte(name=f"scoped_emb_{etype}")
                .prefix_with("MATERIALIZED")
            )
            dist_expr = scoped.c.embedding.cosine_distance(q_vec)
            stmt = (
                select(scoped.c.entity_type, scoped.c.entity_id, dist_expr.label("dist"))
                .order_by(dist_expr.asc())
                .limit(per_type_k)
            )
            for row in (await session.execute(stmt)).all():
                sim = max(0.0, 1.0 - float(row[2] or 1.0))
                scores[(str(row[0]), row[1])] = sim
        else:
            stmt_s = select(
                SemanticEmbedding.entity_type,
                SemanticEmbedding.entity_id,
                SemanticEmbedding.embedding,
            ).where(
                *tenant_cond,
                SemanticEmbedding.model_name == model_name,
                SemanticEmbedding.model_version == model_version,
                SemanticEmbedding.dimension == dimension,
                SemanticEmbedding.status == "ready",
                SemanticEmbedding.entity_type == etype,
                SemanticEmbedding.entity_id.in_(allowed_ids),
                SemanticEmbedding.embedding.is_not(None),
                *(
                    (
                        SemanticEmbedding.no_egress.is_(False),
                        SemanticEmbedding.is_sensitive.is_(False),
                    )
                    if for_external
                    else ()
                ),
            )
            type_scored: list[tuple[float, tuple[str, uuid.UUID]]] = []
            for row in (await session.execute(stmt_s)).all():
                vec = row[2]
                if vec is not None and _has_vec(vec) and len(vec) == dimension:
                    sim = cosine_similarity(q_vec, vec)
                    if sim > 0:
                        type_scored.append((sim, (str(row[0]), row[1])))
            type_scored.sort(key=lambda item: item[0], reverse=True)
            for sim, key in type_scored[:per_type_k]:
                scores[key] = sim

    return scores


async def _count_ready_embeddings(
    session: AsyncSession,
    *,
    model_name: str,
    model_version: str,
    dimension: int,
    eligible_ids_by_type: dict[str, set[uuid.UUID]],
    for_external: bool,
    tenant_id: uuid.UUID | None = None,
) -> int:
    total = 0
    tenant_cond = (SemanticEmbedding.tenant_id == tenant_id,) if tenant_id is not None else ()
    for etype, allowed_ids in eligible_ids_by_type.items():
        if not allowed_ids:
            continue
        stmt = (
            select(func.count())
            .select_from(SemanticEmbedding)
            .where(
                *tenant_cond,
                SemanticEmbedding.model_name == model_name,
                SemanticEmbedding.model_version == model_version,
                SemanticEmbedding.dimension == dimension,
                SemanticEmbedding.status == "ready",
                SemanticEmbedding.entity_type == etype,
                SemanticEmbedding.entity_id.in_(allowed_ids),
                SemanticEmbedding.embedding.is_not(None),
                *(
                    (
                        SemanticEmbedding.no_egress.is_(False),
                        SemanticEmbedding.is_sensitive.is_(False),
                    )
                    if for_external
                    else ()
                ),
            )
        )
        total += int((await session.execute(stmt)).scalar() or 0)
    return total


async def hybrid_search(
    session: AsyncSession,
    req: SemanticSearchRequest,
    *,
    allowed_domain_ids: set[uuid.UUID] | None,
    tenant_id: uuid.UUID | None = None,
    datasource_id: uuid.UUID | None = None,
    allowed_datasource_ids: set[uuid.UUID] | None = None,
    allowed_dataset_ids: set[uuid.UUID] | None = None,
    grants: dict[uuid.UUID, set[str]] | None = None,
    per_type_limits: dict[SearchEntityType, int] | None = None,
    filter_stats: dict[str, int] | None = None,
    settings: Settings | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    query_no_egress: bool = False,
    vector_floor: float | None = None,
    reliable_vector_threshold: float | None = None,
    core_terms: list[str] | None = None,
) -> SemanticSearchResponse:
    """Run pre-filtered 3-channel hybrid search with RRF fusion and explicit degradation reasons."""
    local_filter_stats: dict[str, int] = filter_stats if filter_stats is not None else {}

    # 1. Fail-closed scope checks FIRST (before any DB scan or embedding API call)
    if allowed_domain_ids is not None and not allowed_domain_ids:
        return SemanticSearchResponse(
            query=req.query,
            backend="empty_scope",
            hits=[],
            total=0,
            vector_status="skipped",
            degradation_reason="EMPTY_SCOPE",
            degradation_message="当前账号无可用授权业务域",
            filter_stats=local_filter_stats,
        )
    if (
        req.domain_id is not None
        and allowed_domain_ids is not None
        and req.domain_id not in allowed_domain_ids
    ):
        return SemanticSearchResponse(
            query=req.query,
            backend="empty_scope",
            hits=[],
            total=0,
            vector_status="skipped",
            degradation_reason="EMPTY_SCOPE",
            degradation_message="无权访问请求的业务域",
            filter_stats=local_filter_stats,
        )
    if allowed_datasource_ids is not None and not allowed_datasource_ids:
        return SemanticSearchResponse(
            query=req.query,
            backend="empty_scope",
            hits=[],
            total=0,
            vector_status="skipped",
            degradation_reason="EMPTY_SCOPE",
            degradation_message="当前账号无可用授权数据源",
            filter_stats=local_filter_stats,
        )
    if (
        datasource_id is not None
        and allowed_datasource_ids is not None
        and datasource_id not in allowed_datasource_ids
    ):
        return SemanticSearchResponse(
            query=req.query,
            backend="empty_scope",
            hits=[],
            total=0,
            vector_status="skipped",
            degradation_reason="EMPTY_SCOPE",
            degradation_message="无权访问请求的数据源",
            filter_stats=local_filter_stats,
        )

    is_pg, has_trgm, has_pgvector = await _detect_pg_capabilities(session)
    entity_types = set(req.entity_types or _DEFAULT_ENTITY_TYPES)
    channel_k = max(
        req.top_k * 3,
        max(per_type_limits.values()) * 2 if per_type_limits else 0,
        20,
    )
    q = req.query.strip()

    # 2. Pre-filter ALL authorized semantic assets strictly BEFORE scoring / vector calls
    t_prep = time.perf_counter()
    dom_stmt = select(Domain)
    ds_stmt = select(Dataset)
    if tenant_id is not None:
        dom_stmt = dom_stmt.where(Domain.tenant_id == tenant_id)
        ds_stmt = ds_stmt.where(Dataset.tenant_id == tenant_id)
    domains = {d.id: d for d in (await session.execute(dom_stmt)).scalars().all()}
    datasets = {d.id: d for d in (await session.execute(ds_stmt)).scalars().all()}

    from app.db.models.datasources import DataSource
    from app.modules.access.engine import (
        extract_column_names,
        fields,
        restricted_columns_by_dataset,
    )
    from app.modules.catalog_policy import (
        ambiguous_datasets,
        bound_to,
        field_names,
        metric_key,
        permitted_columns,
        physical_inventory,
        safe_text,
    )
    from app.modules.nl2sql.context_builder import (
        _dim_identifiers,
        _validate_track1_golden,
        _validate_track2_golden,
    )
    from app.modules.query_guard.rules import normalize_dialect

    src_stmt = select(DataSource)
    if tenant_id is not None:
        src_stmt = src_stmt.where(DataSource.tenant_id == tenant_id)
    sources = {s.id: s for s in (await session.execute(src_stmt)).scalars().all()}
    ambiguous = await ambiguous_datasets(session, tenant_id)
    restricted_by_ds = await restricted_columns_by_dataset(session, tenant_id=tenant_id)
    visible = {
        ds.id: permitted_columns(
            ds,
            grants.get(ds.id, set())
            if grants is not None
            else {n for n in fields(ds) if n.casefold() not in restricted_by_ds.get(ds.id, set())},
        )
        for ds in datasets.values()
    }

    catalog = {
        e.dataset_id: e
        for e in await session.scalars(
            select(TableCatalogEntry).where(
                TableCatalogEntry.dataset_id.in_(datasets), TableCatalogEntry.is_active.is_(True)
            )
        )
        if e.dataset_id in datasets and bound_to(e, datasets[e.dataset_id])
    }
    permissions = {did: {n.casefold() for n in cols} for did, cols in visible.items()}
    sensitive_by_ds: dict[uuid.UUID, set[str]] = {did: set() for did in datasets}
    dims_by_ds: dict[uuid.UUID, list[Dimension]] = {}
    dimensions = list(
        await session.scalars(
            select(Dimension).where(
                Dimension.dataset_id.in_(datasets), Dimension.is_active.is_(True)
            )
        )
    )
    for dim in dimensions:
        if dim.tenant_id != datasets[dim.dataset_id].tenant_id:
            continue
        dims_by_ds.setdefault(dim.dataset_id, []).append(dim)
        if dim.no_egress or dim.is_sensitive:
            extracted = extract_column_names(dim.column_expr)
            if extracted is None:
                sensitive_by_ds[dim.dataset_id].update(field_names(datasets[dim.dataset_id]))
                sensitive_by_ds[dim.dataset_id].update(_dim_identifiers(dim))
                permissions[dim.dataset_id].clear()
            else:
                sensitive_by_ds[dim.dataset_id].update(extracted)
                sensitive_by_ds[dim.dataset_id].update(_dim_identifiers(dim))
                permissions[dim.dataset_id] -= extracted
    physical_by_ds: dict[uuid.UUID, set[str]] = {}
    complete_by_ds: dict[uuid.UUID, bool] = {}
    denied_by_ds: dict[uuid.UUID, set[str]] = {}
    dialect_by_ds: dict[uuid.UUID, str] = {}
    for ds_id_k, ds_obj in datasets.items():
        phys, comp = physical_inventory(catalog.get(ds_id_k))
        physical_by_ds[ds_id_k] = phys
        complete_by_ds[ds_id_k] = comp
        denied_by_ds[ds_id_k] = (
            phys | field_names(ds_obj) | restricted_by_ds.get(ds_id_k, set())
        ) - permissions[ds_id_k]
        src_obj = sources.get(ds_obj.datasource_id)
        dialect_by_ds[ds_id_k] = normalize_dialect(src_obj.engine_type if src_obj else "postgres")

    def _src_no_egress(ds_obj: Dataset | None, src_id: uuid.UUID | None = None) -> bool:
        if ds_obj and ds_obj.id in catalog and catalog[ds_obj.id].no_egress:
            return True
        target = ds_obj.datasource_id if ds_obj is not None else src_id
        if target is None:
            return False
        s_obj = sources.get(target)
        return bool(s_obj is not None and (s_obj.connection_meta_json or {}).get("no_egress"))

    def _allowed_domain(did: uuid.UUID) -> bool:
        dom = domains.get(did)
        if dom is None or not dom.is_active:
            _bump_stat(local_filter_stats, "inactive_domain")
            return False
        if allowed_domain_ids is not None and did not in allowed_domain_ids:
            _bump_stat(local_filter_stats, "unauthorized_domain")
            return False
        if req.domain_id is not None and did != req.domain_id:
            _bump_stat(local_filter_stats, "domain_mismatch")
            return False
        return True

    cfg = settings or get_settings()
    eff_floors: dict[str, float] = {
        "keyword": float(cfg.embedding_keyword_floor),
        "fuzzy": float(cfg.embedding_fuzzy_floor),
        "vector": float(vector_floor if vector_floor is not None else cfg.embedding_vector_floor),
    }
    eff_reliable_vec = float(
        reliable_vector_threshold
        if reliable_vector_threshold is not None
        else cfg.embedding_reliable_vector_threshold
    )

    def _allowed_dataset(ds: Dataset) -> bool:
        if ds.id in ambiguous:
            return False
        if not ds.is_active:
            _bump_stat(local_filter_stats, "inactive_dataset")
            return False
        if not _allowed_domain(ds.domain_id):
            return False
        if datasource_id is not None and ds.datasource_id != datasource_id:
            _bump_stat(local_filter_stats, "datasource_mismatch")
            return False
        if allowed_datasource_ids is not None and ds.datasource_id not in allowed_datasource_ids:
            _bump_stat(local_filter_stats, "inaccessible_datasource")
            return False
        if allowed_dataset_ids is not None and ds.id not in allowed_dataset_ids:
            _bump_stat(local_filter_stats, "stage1_table_scoped_out")
            return False
        if req.dataset_id is not None and ds.id != req.dataset_id:
            _bump_stat(local_filter_stats, "dataset_mismatch")
            return False
        return True

    # Build authorized candidate specs: (hit, primary_text, extras, legacy_vec_1536)
    records: list[tuple[SemanticSearchHit, str, list[str], Any]] = []
    safe_ds_texts: dict[uuid.UUID, tuple[str, str]] = {}
    eligible_ids_by_type: dict[str, set[uuid.UUID]] = {}
    scope_has_no_egress = bool(query_no_egress)
    if datasource_id is not None and _src_no_egress(None, datasource_id):
        scope_has_no_egress = True
    if req.domain_id is not None and req.domain_id in domains and domains[req.domain_id].no_egress:
        scope_has_no_egress = True
    if req.dataset_id is not None and req.dataset_id in datasets:
        sel_ds = datasets[req.dataset_id]
        if (
            _src_no_egress(sel_ds)
            or sel_ds.no_egress
            or (sel_ds.domain_id in domains and domains[sel_ds.domain_id].no_egress)
        ):
            scope_has_no_egress = True

    if "dataset" in entity_types:
        for ds in datasets.values():
            if not _allowed_dataset(ds):
                continue
            dom = domains.get(ds.domain_id)
            no_eg = bool(_src_no_egress(ds) or ds.no_egress or (dom.no_egress if dom else False))
            ds_allowed = permissions[ds.id]
            ds_denied = denied_by_ds[ds.id]
            ds_complete = complete_by_ds[ds.id]
            safe_desc = "" if no_eg else safe_text(ds.description, ds_denied, ds_complete)
            raw_time_col = (ds.default_time_column or "").strip()
            safe_time_col = (
                raw_time_col
                if raw_time_col
                and raw_time_col.casefold() in ds_allowed
                and safe_text(raw_time_col, ds_denied, True)
                else None
            )
            safe_ds_name = safe_text(ds.name, ds_denied, ds_complete) or ds.code
            safe_ds_texts[ds.id] = (safe_ds_name, safe_desc)
            safe_col_terms = (
                []
                if no_eg
                else _safe_column_terms(
                    (ds.columns_json or [])[:60], ds_allowed, ds_denied, ds_complete
                )
            )
            hit = SemanticSearchHit(
                entity_type="dataset",
                id=ds.id,
                domain_id=ds.domain_id,
                dataset_id=ds.id,
                code=ds.code,
                name=safe_ds_name,
                score=0.0,
                match_source="pg_trgm" if (is_pg and has_trgm) else "trgm_fallback",
                snippet=safe_desc or ds.source_table,
                no_egress=no_eg,
                metadata={
                    "source_table": ds.source_table,
                    "default_time_column": safe_time_col,
                    "datasource_id": str(ds.datasource_id),
                    "match_reason": "none",
                    "matched_terms": [],
                },
            )
            extras = [
                ds.code,
                safe_desc,
                ds.source_table,
                *safe_col_terms,
            ]
            records.append((hit, safe_ds_name, extras, ds.embedding))
            eligible_ids_by_type.setdefault("dataset", set()).add(ds.id)

    if "metric" in entity_types:
        m_stmt = select(Metric).where(Metric.is_active.is_(True))
        if tenant_id is not None:
            m_stmt = m_stmt.where(Metric.tenant_id == tenant_id)
        metrics = (await session.execute(m_stmt)).scalars().all()
        for m in metrics:
            if m.compute_mode == "python" and m.status != "certified":
                _bump_stat(local_filter_stats, "uncertified_python_metric")
                continue
            m_ds = datasets.get(m.dataset_id)
            if m_ds is None or not _allowed_dataset(m_ds):
                continue
            complete = complete_by_ds[m_ds.id]
            denied = denied_by_ds[m_ds.id]
            canonical_expr = metric_key(
                m,
                permissions[m_ds.id],
                denied=denied,
                dialect=dialect_by_ds[m_ds.id],
            )
            if not canonical_expr:
                continue
            desc = safe_text(m.description, denied, complete)
            safe_syns = [
                s for raw in (m.synonyms_json or []) if (s := safe_text(str(raw), denied, complete))
            ]
            m_meta = m.metadata_json or {}
            safe_aliases = (
                [a for raw in m_meta["aliases"] if (a := safe_text(str(raw), denied, complete))]
                if isinstance(m_meta.get("aliases"), list)
                else []
            )
            safe_m_name = safe_text(m.name, denied, complete) or "业务指标"
            dom = domains.get(m_ds.domain_id)
            no_eg = bool(
                _src_no_egress(m_ds)
                or m.no_egress
                or m_ds.no_egress
                or (dom.no_egress if dom else False)
            )
            safe_expr = None if no_eg else ("" if m.compute_mode == "python" else canonical_expr)
            extras = [
                m.code,
                "" if no_eg else desc,
                safe_expr or "",
                *safe_syns,
                *safe_aliases,
            ]
            hit = SemanticSearchHit(
                entity_type="metric",
                id=m.id,
                domain_id=m_ds.domain_id,
                dataset_id=m_ds.id,
                code=m.code,
                name=safe_m_name,
                score=0.0,
                match_source="pg_trgm" if (is_pg and has_trgm) else "trgm_fallback",
                snippet=("[防出网口径]" if no_eg else (desc or safe_expr or "")),
                no_egress=no_eg,
                metadata={
                    "status": m.status,
                    "version": m.version,
                    "unit": m.unit,
                    "expression_sql": safe_expr,
                    "compute_mode": m.compute_mode,
                    "match_reason": "none",
                    "matched_terms": [],
                },
            )
            records.append((hit, safe_m_name, extras, m.embedding))
            eligible_ids_by_type.setdefault("metric", set()).add(m.id)

    if "dimension" in entity_types:
        d_stmt = select(Dimension).where(Dimension.is_active.is_(True))
        if tenant_id is not None:
            d_stmt = d_stmt.where(Dimension.tenant_id == tenant_id)
        dims = (await session.execute(d_stmt)).scalars().all()
        for dim in dims:
            dim_ds = datasets.get(dim.dataset_id)
            if dim_ds is None or not _allowed_dataset(dim_ds):
                continue
            dim_allowed = permissions[dim.dataset_id]
            dim_denied = denied_by_ds[dim.dataset_id]
            dim_complete = complete_by_ds[dim.dataset_id]
            dim_cols = extract_column_names(dim.column_expr)
            col_restricted = bool(
                dim_denied and (dim_cols is None or dim_cols.intersection(dim_denied))
            )
            if grants is not None and (not dim_cols or not dim_cols <= dim_allowed):
                continue
            sensitive_dim = bool(dim.is_sensitive or dim.no_egress or col_restricted)
            safe_dim_name = (
                "[敏感维度]"
                if sensitive_dim
                else (safe_text(dim.name, dim_denied, dim_complete) or "业务维度")
            )
            safe_dim_desc = (
                "" if sensitive_dim else safe_text(dim.description, dim_denied, dim_complete)
            )
            safe_dim_syns = [
                s
                for raw in (dim.synonyms_json or [])
                if (not sensitive_dim or "=" not in str(raw))
                and (s := safe_text(str(raw), dim_denied, dim_complete))
            ]
            safe_dim_enums = (
                []
                if sensitive_dim
                else [
                    v
                    for raw in (dim.enum_values_json or [])
                    if (v := safe_text(str(raw), dim_denied, dim_complete))
                ]
            )
            extras = [
                dim.code,
                safe_dim_desc,
                "" if sensitive_dim else dim.column_expr,
                *safe_dim_syns,
                *safe_dim_enums,
            ]
            dom = domains.get(dim_ds.domain_id)
            no_eg = bool(
                _src_no_egress(dim_ds)
                or dim.no_egress
                or dim.is_sensitive
                or col_restricted
                or dim_ds.no_egress
                or (dom.no_egress if dom else False)
            )
            hit = SemanticSearchHit(
                entity_type="dimension",
                id=dim.id,
                domain_id=dim_ds.domain_id,
                dataset_id=dim_ds.id,
                code=dim.code,
                name=safe_dim_name,
                score=0.0,
                match_source="pg_trgm" if (is_pg and has_trgm) else "trgm_fallback",
                snippet=(
                    "[敏感维度已脱敏]" if sensitive_dim else (safe_dim_desc or dim.column_expr)
                ),
                no_egress=no_eg,
                metadata={
                    "column_expr": None if sensitive_dim else dim.column_expr,
                    "is_time_dimension": dim.is_time_dimension,
                    "value_mode": dim.value_mode,
                    "default_time_granularity": dim.default_time_granularity,
                    "allowed_granularities": list(dim.allowed_granularities_json or []),
                    "is_sensitive": dim.is_sensitive,
                    "match_reason": "none",
                    "matched_terms": [],
                },
            )
            records.append((hit, safe_dim_name, extras, None))
            eligible_ids_by_type.setdefault("dimension", set()).add(dim.id)

    if "business_rule" in entity_types:
        r_stmt = select(BusinessRule).where(BusinessRule.is_active.is_(True))
        if tenant_id is not None:
            r_stmt = r_stmt.where(BusinessRule.tenant_id == tenant_id)
        rules = (await session.execute(r_stmt)).scalars().all()
        for rule in rules:
            if not _allowed_domain(rule.domain_id):
                continue
            r_ds = datasets.get(rule.dataset_id) if rule.dataset_id else None
            if rule.dataset_id is not None:
                if r_ds is None or not _allowed_dataset(r_ds):
                    continue
                scope_ds_ids = [r_ds.id]
            elif req.dataset_id is not None:
                if req.dataset_id not in datasets or not _allowed_dataset(datasets[req.dataset_id]):
                    continue
                scope_ds_ids = [req.dataset_id]
            else:
                scope_ds_ids = [
                    ds.id
                    for ds in datasets.values()
                    if ds.domain_id == rule.domain_id and ds.is_active
                ]
            if any(did in ambiguous for did in scope_ds_ids):
                _bump_stat(local_filter_stats, "restricted_business_rule")
                continue
            r_denied: set[str] = set()
            r_allowed: set[str] = set()
            r_complete = True
            for did in scope_ds_ids:
                r_denied.update(denied_by_ds[did])
                r_allowed.update(permissions[did])
                r_complete = r_complete and complete_by_ds[did]
            r_dialect = dialect_by_ds[r_ds.id] if r_ds else "postgres"
            if not _rule_sql_allowed(
                rule.sql_expr,
                allowed_cf=r_allowed,
                denied_cf=r_denied,
                dialect=r_dialect,
                require_all_in_allowed=r_ds is not None,
            ):
                _bump_stat(local_filter_stats, "restricted_business_rule")
                continue
            safe_title = safe_text(rule.title, r_denied, r_complete)
            safe_rule_text = safe_text(rule.rule_text, r_denied, r_complete)
            if not safe_title or (rule.rule_text and not safe_rule_text):
                _bump_stat(local_filter_stats, "restricted_business_rule")
                continue
            safe_triggers = [
                t
                for raw in (rule.triggers_json or [])
                if (t := safe_text(str(raw), r_denied, r_complete))
            ]
            dom = domains.get(rule.domain_id)
            no_eg = bool(
                _src_no_egress(r_ds)
                or (r_ds.no_egress if r_ds else False)
                or (dom.no_egress if dom else False)
            )
            extras = [
                rule.code or "",
                "" if no_eg else safe_rule_text,
                "" if no_eg else (rule.sql_expr or ""),
                *safe_triggers,
            ]
            hit = SemanticSearchHit(
                entity_type="business_rule",
                id=rule.id,
                domain_id=rule.domain_id,
                dataset_id=rule.dataset_id,
                code=rule.code,
                name=safe_title,
                score=0.0,
                match_source="pg_trgm" if (is_pg and has_trgm) else "trgm_fallback",
                snippet=("[防出网规则]" if no_eg else safe_rule_text),
                no_egress=no_eg,
                metadata={
                    "rule_type": rule.rule_type,
                    "priority": rule.priority,
                    "sql_expr": None if no_eg else rule.sql_expr,
                    "scope": "dataset" if rule.dataset_id else "domain",
                    "match_reason": "none",
                    "matched_terms": [],
                },
            )
            records.append((hit, safe_title, extras, None))
            eligible_ids_by_type.setdefault("business_rule", set()).add(rule.id)

    if "golden_sql" in entity_types:
        g_stmt = select(GoldenSQL)
        if tenant_id is not None:
            g_stmt = g_stmt.where(GoldenSQL.tenant_id == tenant_id)
        if not req.include_unverified:
            g_stmt = g_stmt.where(GoldenSQL.is_verified.is_(True))
        golden_rows = (await session.execute(g_stmt)).scalars().all()
        metrics_by_ds_cache: dict[uuid.UUID, dict[str, Metric]] = {}
        if golden_rows:
            g_ds_ids = {g.dataset_id for g in golden_rows if g.dataset_id in datasets}
            if g_ds_ids:
                gm_rows = list(
                    await session.scalars(
                        select(Metric).where(
                            Metric.dataset_id.in_(g_ds_ids),
                            Metric.is_active.is_(True),
                        )
                    )
                )
                for gm in gm_rows:
                    if gm.tenant_id == datasets[gm.dataset_id].tenant_id:
                        metrics_by_ds_cache.setdefault(gm.dataset_id, {})[gm.code.casefold()] = gm
        for g in golden_rows:
            if not req.include_unverified and str(g.status or "verified").casefold() in (
                _INELIGIBLE_GOLDEN_STATUSES
            ):
                _bump_stat(local_filter_stats, "ineligible_golden_sql")
                continue
            g_ds = datasets.get(g.dataset_id)
            if g_ds is None or not _allowed_dataset(g_ds):
                continue
            g_denied = denied_by_ds[g_ds.id]
            g_complete = complete_by_ds[g_ds.id]
            g_allowed = permissions[g_ds.id]
            g_sens = sensitive_by_ds[g_ds.id]
            g_dialect = dialect_by_ds[g_ds.id]
            g_question = safe_text(g.question, g_denied, g_complete)
            if not g_question:
                _bump_stat(local_filter_stats, "restricted_golden_sql")
                continue
            validated_sql: str | None = None
            if (g.sql_text or "").strip():
                validated_sql, _g_err = _validate_track2_golden(
                    g,
                    dataset=g_ds,
                    dialect=g_dialect,
                    restricted=g_denied,
                    sensitive_cols=g_sens,
                    require_verified=not req.include_unverified,
                )
                if validated_sql is None:
                    _bump_stat(local_filter_stats, "invalid_golden_sql")
                    continue
            elif isinstance(g.spec_json, dict) and g.spec_json:
                g_dims = dims_by_ds.get(g_ds.id, [])
                g_metrics = {
                    k: m
                    for k, m in metrics_by_ds_cache.get(g_ds.id, {}).items()
                    if metric_key(m, g_allowed, denied=g_denied, dialect=g_dialect)
                }
                validated_spec, _s_err = _validate_track1_golden(
                    g,
                    dataset=g_ds,
                    metrics_by_code=g_metrics,
                    dims_by_code={d.code.casefold(): d for d in g_dims},
                    allowed_col_names=g_allowed,
                    restricted=g_denied,
                    sensitive_dim_keys=g_sens,
                    protected_filter_keys={
                        d.code.casefold()
                        for d in g_dims
                        if d.value_mode == "open_entity" or d.no_egress or d.is_sensitive
                    },
                    require_verified=not req.include_unverified,
                )
                if validated_spec is None:
                    _bump_stat(local_filter_stats, "invalid_golden_sql")
                    continue
                validated_sql = ""
            else:
                _bump_stat(local_filter_stats, "invalid_golden_sql")
                continue
            safe_variants = [
                v
                for raw in (g.variants_json or [])
                if (v := safe_text(str(raw), g_denied, g_complete))
            ]
            safe_tags = [
                t for raw in (g.tags_json or []) if (t := safe_text(str(raw), g_denied, g_complete))
            ]
            safe_mcodes = [
                mc
                for raw in (g.metric_codes_json or [])
                if (mc := safe_text(str(raw), g_denied, g_complete))
            ]
            extras = [
                g.code or "",
                *safe_variants,
                *safe_tags,
                *safe_mcodes,
            ]
            dom = domains.get(g_ds.domain_id)
            no_eg = bool(
                _src_no_egress(g_ds) or g_ds.no_egress or (dom.no_egress if dom else False)
            )
            hit = SemanticSearchHit(
                entity_type="golden_sql",
                id=g.id,
                domain_id=g_ds.domain_id,
                dataset_id=g_ds.id,
                code=g.code,
                name=g_question,
                score=0.0,
                match_source="pg_trgm" if (is_pg and has_trgm) else "trgm_fallback",
                snippet=("[防出网标准问答]" if no_eg else validated_sql[:180]),
                no_egress=no_eg,
                metadata={
                    "dialect": g.dialect,
                    "is_verified": g.is_verified,
                    "status": g.status,
                    "has_spec_json": isinstance(g.spec_json, dict) and bool(g.spec_json),
                    "sql_text": None if no_eg else validated_sql,
                    "metric_codes": safe_mcodes,
                    "hit_count": g.hit_count,
                    "match_reason": "none",
                    "matched_terms": [],
                },
            )
            records.append((hit, g_question, extras, g.embedding))
            eligible_ids_by_type.setdefault("golden_sql", set()).add(g.id)

    if "table_catalog" in entity_types:
        cat_stmt = select(TableCatalogEntry).where(TableCatalogEntry.is_active.is_(True))
        if tenant_id is not None:
            cat_stmt = cat_stmt.where(TableCatalogEntry.tenant_id == tenant_id)
        cat_rows = (await session.execute(cat_stmt)).scalars().all()
        for ce in cat_rows:
            if datasource_id is not None and ce.datasource_id != datasource_id:
                _bump_stat(local_filter_stats, "datasource_mismatch")
                continue
            if (
                allowed_datasource_ids is not None
                and ce.datasource_id not in allowed_datasource_ids
            ):
                _bump_stat(local_filter_stats, "inaccessible_datasource")
                continue
            if ce.domain_id is not None:
                if not _allowed_domain(ce.domain_id):
                    continue
            elif req.domain_id is not None:
                _bump_stat(local_filter_stats, "domain_mismatch")
                continue
            elif allowed_domain_ids is not None:
                _bump_stat(local_filter_stats, "unauthorized_domain")
                continue
            ce_ds = datasets.get(ce.dataset_id) if ce.dataset_id else None
            if ce.is_modeled != (ce.dataset_id is not None):
                continue
            if ce.is_modeled and (
                ce_ds is None or not _allowed_dataset(ce_ds) or not bound_to(ce, ce_ds)
            ):
                _bump_stat(local_filter_stats, "inactive_dataset")
                continue
            if allowed_dataset_ids is not None and ce.dataset_id not in allowed_dataset_ids:
                _bump_stat(local_filter_stats, "stage1_table_scoped_out")
                continue
            dom = domains.get(ce.domain_id) if ce.domain_id else None
            no_eg = bool(
                _src_no_egress(ce_ds, ce.datasource_id)
                or ce.no_egress
                or (ce_ds.no_egress if ce_ds else False)
                or (dom.no_egress if dom else False)
            )
            qualified = f"{ce.schema_name}.{ce.table_name}" if ce.schema_name else ce.table_name
            if ce_ds is not None:
                ce_phys, ce_complete = physical_inventory(ce)
                tc_allowed = permissions[ce_ds.id]
                tc_denied = denied_by_ds[ce_ds.id] | (ce_phys - tc_allowed)
                tc_complete = complete_by_ds[ce_ds.id] and ce_complete
                safe_tc_name = (
                    safe_text(ce.display_name or ce.table_name, tc_denied, tc_complete)
                    or ce.table_name
                )
                safe_tc_comment = (
                    "" if no_eg else safe_text(ce.table_comment, tc_denied, tc_complete)
                )
                safe_tc_desc = (
                    "" if no_eg else safe_text(ce.business_description, tc_denied, tc_complete)
                )
                safe_aliases = (
                    []
                    if no_eg
                    else [
                        a
                        for raw in (ce.aliases_json or [])
                        if (a := safe_text(str(raw), tc_denied, tc_complete))
                    ]
                )
                safe_samples = (
                    []
                    if no_eg
                    else [
                        sq
                        for raw in (ce.sample_questions_json or [])
                        if (sq := safe_text(str(raw), tc_denied, tc_complete))
                    ]
                )
                col_extras = (
                    []
                    if no_eg
                    else _safe_column_terms(
                        (ce.column_comments_json or [])[:60], tc_allowed, tc_denied, tc_complete
                    )
                )
            else:
                safe_tc_name = ce.table_name if no_eg else (ce.display_name or ce.table_name)
                safe_tc_comment = "" if no_eg else ce.table_comment
                safe_tc_desc = "" if no_eg else ce.business_description
                safe_aliases = [] if no_eg else [str(a) for a in (ce.aliases_json or []) if a]
                safe_samples = (
                    [] if no_eg else [str(sq) for sq in (ce.sample_questions_json or []) if sq]
                )
                col_extras = []
            hit = SemanticSearchHit(
                entity_type="table_catalog",
                id=ce.id,
                domain_id=ce.domain_id,
                dataset_id=ce.dataset_id,
                code=ce_ds.code if ce_ds else ce.table_name,
                name=safe_tc_name,
                score=0.0,
                match_source="pg_trgm" if (is_pg and has_trgm) else "trgm_fallback",
                snippet=safe_tc_desc or safe_tc_comment or qualified,
                no_egress=no_eg,
                metadata={
                    "dataset_code": ce_ds.code if ce_ds else None,
                    "table_name": ce.table_name,
                    "schema_name": ce.schema_name,
                    "is_modeled": ce.is_modeled,
                    "table_comment": safe_tc_comment,
                    "match_reason": "none",
                    "matched_terms": [],
                },
            )
            extras = [
                ce.table_name,
                qualified,
                safe_tc_comment,
                safe_tc_desc,
                *safe_aliases,
                *safe_samples,
                *col_extras,
            ]
            records.append((hit, safe_tc_name, extras, None))
            eligible_ids_by_type.setdefault("table_catalog", set()).add(ce.id)

    for record, _, _, _ in records:
        if record.no_egress or (
            record.dataset_id in catalog and catalog[record.dataset_id].no_egress
        ):
            eligible_ids_by_type[record.entity_type].discard(record.id)
    total_eligible = sum(len(v) for v in eligible_ids_by_type.values())
    # Fail-closed: if ANY authorized candidate in a mixed scope forbids egress,
    # never send the raw user question to an external embedding endpoint.
    if records and any(h.no_egress for h, _, _, _ in records):
        scope_has_no_egress = True
    prep_ms = max(0, int((time.perf_counter() - t_prep) * 1000))

    def _safe_channel_match_item(
        h: SemanticSearchHit, raw_score: float, rank: int, reason: str
    ) -> dict[str, Any]:
        ds_obj = datasets.get(h.dataset_id) if h.dataset_id else None
        safe_name = (
            "[敏感维度]"
            if (h.entity_type == "dimension" and h.metadata.get("is_sensitive"))
            else h.name
        )
        return {
            "entity_type": h.entity_type,
            "code": h.code or "",
            "name": safe_name,
            "dataset_code": h.metadata.get("dataset_code") or (ds_obj.code if ds_obj else None),
            "table_name": h.metadata.get("table_name") or (ds_obj.source_table if ds_obj else None),
            "raw_score": round(raw_score, 4),
            "rank": rank,
            "match_reason": reason,
        }

    # 3. Channel 1: Keyword retrieval
    t_kw = time.perf_counter()
    kw_scores: dict[tuple[str, uuid.UUID], tuple[float, str, list[str]]] = {}
    kw_ranked_items: list[tuple[float, SemanticSearchHit, str]] = []
    for hit, primary, extras, _ in records:
        ks, kr, kt = _pure_keyword_score_detail(q, primary, extras)
        kw_scores[(hit.entity_type, hit.id)] = (ks, kr, kt)
        if ks >= eff_floors["keyword"]:
            kw_ranked_items.append((ks, hit, kr))
    kw_ranked_items.sort(key=lambda item: (-item[0], item[1].entity_type, item[1].code or ""))
    kw_hits = len(kw_ranked_items)
    kw_ms = max(0, int((time.perf_counter() - t_kw) * 1000))
    kw_diag = RetrievalChannelDiagnostic(
        channel="keyword",
        engine="lexical_bigram",
        invoked=True,
        status="ok",
        latency_ms=kw_ms,
        hit_count=kw_hits,
        matches=[
            _safe_channel_match_item(h, sc, idx, rsn)
            for idx, (sc, h, rsn) in enumerate(kw_ranked_items[:10], start=1)
        ],
    )

    # 4. Channel 2: Fuzzy text retrieval (PostgreSQL pg_trgm when available + portable fallback)
    t_fz = time.perf_counter()
    fz_scores: dict[tuple[str, uuid.UUID], tuple[float, str]] = {}
    fz_engine = "portable_trigram"
    pg_ds_sims: dict[uuid.UUID, float] = {}
    if is_pg and has_trgm and eligible_ids_by_type.get("dataset"):
        try:
            ds_items = [
                (str(did), safe_name, safe_desc)
                for did in eligible_ids_by_type["dataset"]
                if (pair := safe_ds_texts.get(did)) is not None
                for safe_name, safe_desc in (pair,)
            ]
            if ds_items:
                # Score pg_trgm strictly on the already-filtered name and description,
                # never against raw Dataset.name/code/description columns.
                sim_rows = values(
                    column("id", String),
                    column("safe_name", String),
                    column("safe_desc", String),
                    name="filtered_ds_texts",
                ).data(ds_items)
                sim_expr = func.greatest(
                    func.similarity(sim_rows.c.safe_name, q),
                    func.similarity(sim_rows.c.safe_desc, q),
                )
                pg_stmt = (
                    select(sim_rows.c.id, sim_expr.label("sim"))
                    .order_by(sim_expr.desc())
                    .limit(channel_k)
                )
                for row in (await session.execute(pg_stmt)).all():
                    pg_ds_sims[uuid.UUID(str(row[0]))] = float(row[1] or 0.0)
            fz_engine = "pg_trgm"
        except Exception as exc:
            logger.warning("PG trigram query fell back to portable: %s", type(exc).__name__)
            fz_engine = "portable_trigram"

    fz_ranked_items: list[tuple[float, SemanticSearchHit, str]] = []
    for hit, primary, extras, _ in records:
        fs, f_term = _fuzzy_score_detail(q, primary, extras)
        if hit.entity_type == "dataset" and hit.id in pg_ds_sims:
            fs = max(fs, pg_ds_sims[hit.id])
        fz_scores[(hit.entity_type, hit.id)] = (fs, f_term)
        if fs >= eff_floors["fuzzy"]:
            fz_ranked_items.append((fs, hit, fz_engine))
    fz_ranked_items.sort(key=lambda item: (-item[0], item[1].entity_type, item[1].code or ""))
    fz_hits = len(fz_ranked_items)
    fz_ms = max(0, int((time.perf_counter() - t_fz) * 1000))
    fz_diag = RetrievalChannelDiagnostic(
        channel="fuzzy",
        engine=fz_engine,
        invoked=True,
        status="ok",
        latency_ms=fz_ms,
        hit_count=fz_hits,
        matches=[
            _safe_channel_match_item(h, sc, idx, rsn)
            for idx, (sc, h, rsn) in enumerate(fz_ranked_items[:10], start=1)
        ],
    )

    # 5. Channel 3: Real Vector retrieval (strict isolation + zero forgery + real fallback reason)
    t_vec = time.perf_counter()
    vec_scores: dict[tuple[str, uuid.UUID], float] = {}
    vec_active = False
    vec_status: Any = "skipped"
    degradation_reason: str | None = None
    degradation_message: str | None = None
    vec_profile_meta: dict[str, Any] | None = None
    vec_engine = "none"
    vec_invoked = False
    vec_diag_status: Any = "skipped"
    vec_error_code: str | None = None
    vec_reason: str | None = None
    vec_coverage: float | None = None
    ready_count: int | None = None

    cfg = settings or get_settings()
    prof = None
    active_provider: EmbeddingProvider | None = None
    cfg_err_code: str | None = None
    cfg_err_reason: str | None = None
    if embedding_provider is not None:
        prof = embedding_provider.profile
        active_provider = embedding_provider
        vec_profile_meta = prof.to_safe_dict()
    else:
        prof, active_provider, cfg_err_code, cfg_err_reason = resolve_embedding_provider(cfg)
        vec_profile_meta = prof.to_safe_dict() if prof is not None else None

    if active_provider is not None and prof is not None:
        vec_engine = "pgvector" if (is_pg and has_pgvector) else f"{prof.provider}_cosine"
        if scope_has_no_egress and prof.is_external_endpoint:
            vec_status = "fallback_text"
            vec_diag_status = "skipped"
            degradation_reason = "NO_EGRESS_POLICY"
            degradation_message = "当前域或数据集禁止出网，已跳过外部 Embedding 并回退文本检索"
            vec_error_code = degradation_reason
            vec_reason = degradation_message
            _bump_stat(local_filter_stats, "embedding_skipped_no_egress")
        elif total_eligible == 0:
            vec_status = "skipped"
            degradation_reason = "EMPTY_SCOPE"
            degradation_message = "无授权可检索语义资产"
            vec_reason = degradation_message
        else:
            # Check index readiness BEFORE making an outbound/local query embedding request
            ready_count = await _count_ready_embeddings(
                session,
                model_name=prof.model_name,
                model_version=prof.model_version,
                dimension=prof.dimension,
                eligible_ids_by_type=eligible_ids_by_type,
                for_external=prof.is_external_endpoint,
                tenant_id=tenant_id,
            )
            vec_coverage = round(ready_count / total_eligible, 4) if total_eligible > 0 else 0.0
            if ready_count == 0:
                vec_status = "fallback_text"
                vec_diag_status = "fallback"
                degradation_reason = "EMBEDDING_INDEX_NOT_READY"
                degradation_message = (
                    f"模型 {prof.model_name}@{prof.model_version}({prof.dimension}维) "
                    "尚无可用向量索引，已回退文本检索"
                )
                vec_error_code = degradation_reason
                vec_reason = degradation_message
            else:
                vec_invoked = True
                try:
                    # Only send external request when scope allows egress
                    q_vecs = await active_provider.embed_texts(
                        [q],
                        content_kind="query",
                        no_egress=scope_has_no_egress,
                    )
                    q_vec = q_vecs[0]
                    vec_scores = await _load_profile_vector_scores(
                        session,
                        is_pg=is_pg,
                        has_pgvector=has_pgvector,
                        model_name=prof.model_name,
                        model_version=prof.model_version,
                        dimension=prof.dimension,
                        q_vec=q_vec,
                        eligible_ids_by_type=eligible_ids_by_type,
                        for_external=prof.is_external_endpoint,
                        per_type_k=channel_k,
                        tenant_id=tenant_id,
                    )
                    vec_active = True
                    vec_status = "used"
                    vec_diag_status = "ok"
                    if ready_count < total_eligible:
                        degradation_reason = "EMBEDDING_INDEX_PARTIAL"
                        degradation_message = (
                            f"向量索引部分就绪（{ready_count}/{total_eligible}），"
                            "缺失资产仅由文本通道召回"
                        )
                        vec_reason = degradation_message
                except EmbeddingProviderError as exc:
                    vec_status = "fallback_text"
                    vec_diag_status = "error"
                    degradation_reason = exc.code
                    degradation_message = redact_text(exc.detail)
                    vec_error_code = exc.code
                    vec_reason = degradation_message
                except Exception as exc:
                    vec_status = "fallback_text"
                    vec_diag_status = "error"
                    degradation_reason = "EMBEDDING_RUNTIME_ERROR"
                    degradation_message = f"向量检索异常 ({type(exc).__name__})，已回退文本检索"
                    vec_error_code = degradation_reason
                    vec_reason = degradation_message
    elif _has_vec(req.query_embedding):
        # Legacy vector(1536) compatibility (strict 1536 on PG; exact matching dim on SQLite JSON)
        q_legacy = req.query_embedding or []
        vec_engine = "legacy_vector_1536" if is_pg else "legacy_vector_json"
        if not is_pg or len(q_legacy) == 1536:
            vec_invoked = True
            for hit, _primary, _extras, legacy_vec in records:
                if hit.no_egress or (
                    hit.dataset_id in catalog and catalog[hit.dataset_id].no_egress
                ):
                    continue
                if _has_vec(legacy_vec) and len(legacy_vec) == len(q_legacy):
                    sim = cosine_similarity(q_legacy, legacy_vec)
                    if sim > 0:
                        vec_scores[(hit.entity_type, hit.id)] = sim
            vec_active = bool(vec_scores)
            vec_status = "legacy_param"
            vec_diag_status = "ok"
            vec_profile_meta = {
                "provider": "legacy_param",
                "model_name": "legacy_1536" if is_pg else "legacy_json",
                "model_version": "legacy",
                "dimension": len(q_legacy),
            }
            vec_reason = f"使用调用方显式传入的 {len(q_legacy)} 维向量兼容查询"
        else:
            vec_status = "fallback_text"
            vec_diag_status = "error"
            degradation_reason = "EMBEDDING_DIMENSION_MISMATCH"
            degradation_message = (
                f"兼容向量列仅支持 1536 维，收到 {len(q_legacy)} 维，已回退文本检索"
            )
            vec_error_code = degradation_reason
            vec_reason = degradation_message
    else:
        vec_status = "fallback_text"
        vec_diag_status = "fallback" if cfg_err_code != "EMBEDDING_DISABLED" else "skipped"
        degradation_reason = cfg_err_code or "EMBEDDING_DISABLED"
        degradation_message = cfg_err_reason or "未启用 Embedding 服务，已回退文本检索"
        vec_error_code = degradation_reason
        vec_reason = degradation_message

    vec_ranked_items: list[tuple[float, SemanticSearchHit]] = []
    if vec_active:
        for hit, _primary, _extras, _ in records:
            vs = vec_scores.get((hit.entity_type, hit.id), 0.0)
            if vs >= eff_floors["vector"]:
                vec_ranked_items.append((vs, hit))
        vec_ranked_items.sort(key=lambda item: (-item[0], item[1].entity_type, item[1].code or ""))
    vec_hit_count = len(vec_ranked_items)
    vec_ms = max(0, int((time.perf_counter() - t_vec) * 1000))
    vec_diag = RetrievalChannelDiagnostic(
        channel="vector",
        engine=vec_engine,
        invoked=vec_invoked,
        status=vec_diag_status,
        latency_ms=vec_ms,
        hit_count=vec_hit_count,
        error_code=vec_error_code,
        reason=vec_reason,
        model_name=vec_profile_meta.get("model_name") if vec_profile_meta else None,
        model_version=vec_profile_meta.get("model_version") if vec_profile_meta else None,
        dimension=vec_profile_meta.get("dimension") if vec_profile_meta else None,
        index_coverage=vec_coverage,
        indexed_count=ready_count,
        eligible_count=total_eligible,
        matches=[
            _safe_channel_match_item(h, sc, idx, "vector_cosine")
            for idx, (sc, h) in enumerate(vec_ranked_items[:10], start=1)
        ],
    )

    # 6. Assemble candidate tuples per entity_type -> RRF dedup -> business reranking
    t_fuse = time.perf_counter()
    source_prefix = "pg_" if (is_pg and (has_trgm or has_pgvector)) else ""
    grouped_entries: dict[
        SearchEntityType, list[tuple[float, float, float, bool, SemanticSearchHit]]
    ] = {}
    for hit, _primary, _extras, _ in records:
        key = (hit.entity_type, hit.id)
        ks, kr, kt = kw_scores[key]
        fs, ft = fz_scores[key]
        vs = vec_scores.get(key, 0.0)
        has_v = vec_active and key in vec_scores
        merged_terms = list(kt)
        if ft and ft not in merged_terms and fs >= eff_floors["fuzzy"] and len(merged_terms) < 5:
            merged_terms.append(ft)
        enriched_hit = hit.model_copy(
            update={
                "metadata": {
                    **hit.metadata,
                    "match_reason": kr
                    if ks >= eff_floors["keyword"]
                    else ("trigram" if fs >= eff_floors["fuzzy"] else "none"),
                    "matched_terms": merged_terms,
                }
            }
        )
        grouped_entries.setdefault(hit.entity_type, []).append((ks, fs, vs, has_v, enriched_hit))

    fusion_agg: dict[str, int] = {
        "keyword_top": 0,
        "fuzzy_top": 0,
        "vector_top": 0,
        "pre_dedup": 0,
        "post_dedup": 0,
        "reranked_count": 0,
    }
    hits: list[SemanticSearchHit] = []
    if per_type_limits is not None:
        for etype, entries in grouped_entries.items():
            limit = per_type_limits.get(etype, req.top_k)
            fused_type, st = _fuse_three_channels_rrf(
                entries,
                channel_k=max(limit * 2, 20),
                vector_active=vec_active,
                vector_profile_meta=vec_profile_meta,
                source_prefix=source_prefix,
                floors=eff_floors,
                reliable_vector_threshold=eff_reliable_vec,
            )
            for fk, fv in st.items():
                fusion_agg[fk] += fv
            hits.extend(fused_type[:limit])
        hits.sort(
            key=lambda h: (
                -h.score,
                -float(h.metadata.get("rrf_score") or 0.0),
                h.entity_type,
                h.code or "",
            )
        )
    else:
        all_entries = [e for bucket in grouped_entries.values() for e in bucket]
        hits, fusion_agg = _fuse_three_channels_rrf(
            all_entries,
            channel_k=channel_k,
            vector_active=vec_active,
            vector_profile_meta=vec_profile_meta,
            source_prefix=source_prefix,
            floors=eff_floors,
            reliable_vector_threshold=eff_reliable_vec,
        )
        hits = hits[: req.top_k]

    fuse_ms = max(0, int((time.perf_counter() - t_fuse) * 1000))

    if is_pg and (has_trgm or has_pgvector):
        backend = (
            "pg_hybrid"
            if (has_trgm and vec_active)
            else ("pg_trgm" if has_trgm else ("pgvector" if vec_active else "portable_fallback"))
        )
    else:
        backend = "hybrid" if vec_active else "portable_fallback"

    return SemanticSearchResponse(
        query=req.query,
        backend=backend,
        hits=hits,
        total=len(hits),
        vector_status=vec_status,
        degradation_reason=degradation_reason,
        degradation_message=degradation_message,
        vector_profile=vec_profile_meta,
        channels=[kw_diag, fz_diag, vec_diag],
        fusion_summary={
            "method": "rrf",
            "rrf_k": RRF_K,
            "weights": dict(RRF_CHANNEL_WEIGHTS),
            "channel_floors": dict(eff_floors),
            "reliable_vector_threshold": eff_reliable_vec,
            "active_channels": ["keyword", "fuzzy"] + (["vector"] if vec_active else []),
            "prep_latency_ms": prep_ms,
            "fusion_latency_ms": fuse_ms,
            **fusion_agg,
            "final_hits": len(hits),
        },
        filter_stats=local_filter_stats,
    )
