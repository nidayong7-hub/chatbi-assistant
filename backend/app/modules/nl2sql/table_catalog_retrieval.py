"""Two-stage table catalog recall and core business term coverage gating."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.models.semantic import (
    BusinessRule,
    Dataset,
    Dimension,
    Domain,
    GoldenSQL,
    Metric,
    TableCatalogEntry,
)
from app.modules.semantic.embeddings.provider import EmbeddingProvider
from app.modules.semantic.retrieval import (
    _pure_keyword_score_detail,
    hybrid_search,
)
from app.modules.semantic.schemas import (
    RetrievalChannelDiagnostic,
    SemanticSearchHit,
    SemanticSearchRequest,
)

# Strip time windows, granularities, generic grouping cues, measure words & particles
_TIME_STRIP_RE = re.compile(
    r"(今年|去年|前年|本年|本月|当月|上月|上个月|本周|上周|本季(?:度)?|上季(?:度)?|"
    r"第[一二三四]季度|[一二三四]季度|q[1-4]|今日|今天|昨天|昨日|"
    r"近\s*\d+\s*[天周月季年]|最近\s*\d+\s*[天周月季年]|"
    r"\d{4}\s*[-/年]\s*\d{1,2}\s*月?|\d{4}\s*年|\d{1,2}\s*月|"
    r"按[日周月季年]|每[日天周月季年]|逐[日天月季年]|同比|环比|趋势|同期|ytd|mtd|qtd)",
    re.IGNORECASE,
)

_GROUP_DIM_STRIP_RE = re.compile(
    r"(?:按照|按|各个|各|分|每|不同)\s*"
    r"(?:地市|城市|地区|区县|辖区|省份|省市|省|市|县|区域|大区|片区|部门|机构|科室|警种|"
    r"渠道|来源|类型|类别|品类|行业|门店|品牌|性别|年龄段|年份|月份|季度|日期|时间|周|天|日)",
    re.IGNORECASE,
)

_LEADING_NOISE_RE = re.compile(
    r"(帮我(?:看|查|统计|算|分析|列)?一下|请(?:帮我)?|查询|查看|统计|分析|展示|汇总|计算|列出|给出|"
    r"我想知道|想知道|对比一下|对比|比较|全量|全部|所有|整体|总体|各自|分别|以及|同时|其中|一下|"
    r"那它|它呢|他们|它们|刚才|上面|上一轮|上一个|继续|再看|再查|换成|改成)",
    re.IGNORECASE,
)

_SPLIT_RE = re.compile(r"[\s、,，。;；:：?!？！/\\|()（）\[\]【】\"'“”‘’+]+")

_CORE_STOPWORDS: frozenset[str] = frozenset(
    {
        "数",
        "总数",
        "数量",
        "总计",
        "合计",
        "汇总",
        "累计",
        "均值",
        "平均",
        "占比",
        "比例",
        "比率",
        "排名",
        "排行",
        "多少",
        "哪些",
        "什么",
        "如何",
        "情况",
        "数据",
        "记录",
        "明细",
        "列表",
        "结果",
        "指标",
        "维度",
        "金额",
        "总额",
        "总量",
        "增长率",
        "增幅",
        "变化",
        "对比",
        "分析",
        "地市",
        "城市",
        "地区",
        "区县",
        "辖区",
        "部门",
        "月份",
        "季度",
        "年份",
        "日期",
        "时间",
        "今日",
        "今年",
        "去年",
        "本月",
        "上月",
        "本周",
        "上周",
        "这个",
        "那个",
        "这些",
        "那些",
        "两边",
        "前几个",
        "只看",
        "仅看",
        "仅限",
        "排除",
        "不含",
        "剔除",
        "超过",
        "高于",
        "低于",
        "大于",
        "小于",
        "等于",
        "top",
    }
)

_TRAILING_MEASURE_SUFFIXES: tuple[str, ...] = (
    "同比增长率",
    "环比增长率",
    "增长率",
    "总数量",
    "总金额",
    "总数",
    "总量",
    "数量",
    "总额",
    "占比",
    "比例",
    "比率",
    "均值",
    "排名",
    "排行",
    "明细",
    "数",
    "量",
    "率",
    "额",
    "值",
)

_LEADING_CONNECTORS: tuple[str, ...] = ("的", "和", "与", "及", "或", "在", "对", "把", "按", "各")
_TRAILING_CONNECTORS: tuple[str, ...] = (
    "的",
    "和",
    "与",
    "及",
    "或",
    "里",
    "中",
    "内",
    "上",
    "下",
    "呢",
    "吗",
    "啊",
    "吧",
    "呀",
)


def _strip_term_affixes(raw: str) -> str:
    tok = raw.strip().lower()
    if not tok:
        return ""
    changed = True
    while changed and tok:
        changed = False
        for lead in _LEADING_CONNECTORS:
            if tok.startswith(lead) and len(tok) > len(lead):
                tok = tok[len(lead) :].strip()
                changed = True
        for trail in _TRAILING_CONNECTORS:
            if tok.endswith(trail) and len(tok) > len(trail):
                tok = tok[: -len(trail)].strip()
                changed = True
    # Strip measure suffix ONLY when remaining core business stem stays >= 2 chars
    for suf in _TRAILING_MEASURE_SUFFIXES:
        if tok.endswith(suf) and len(tok) - len(suf) >= 2:
            tok = tok[: -len(suf)].strip()
            break
    # Strip residual leading "各/按/分" when followed by >=2 chars
    if len(tok) >= 3 and tok[0] in ("各", "按", "分", "每"):
        tok = tok[1:]
    # Strip residual leading/trailing "的"
    tok = tok.strip("的")
    return tok


def extract_core_business_terms(question: str) -> list[str]:
    """Extract core domain/entity nouns from a question, stripping time/agg/group fillers."""
    cleaned = _TIME_STRIP_RE.sub(" ", question.strip())
    cleaned = _GROUP_DIM_STRIP_RE.sub(" ", cleaned)
    cleaned = _LEADING_NOISE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\btop\s*\d+\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"前\s*\d+\s*(?:名|个|位|条)?", " ", cleaned)
    cleaned = re.sub(r"超过\s*\d+", " ", cleaned)

    terms: list[str] = []
    for raw_piece in _SPLIT_RE.split(cleaned):
        if not raw_piece:
            continue
        # Further split on conjunctions "和/与/及/或" only for long segments
        sub_pieces = re.split(r"(?:和|与|及|或)", raw_piece) if len(raw_piece) >= 5 else [raw_piece]
        for sub in sub_pieces:
            stem = _strip_term_affixes(sub)
            if not stem or stem.isdigit() or len(stem) < 2:
                continue
            if stem in _CORE_STOPWORDS:
                continue
            # Also drop pure residual time/grain words like "2026" or "月度"
            if re.fullmatch(r"\d+[a-z]*", stem):
                continue
            if stem not in terms:
                terms.append(stem)
    return terms[:8]


def _overlapping_cjk_bigrams(text: str) -> list[str]:
    bigrams: list[str] = []
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg not in bigrams:
                bigrams.append(bg)
    return bigrams


_NEGATION_CLAUSE_RE = re.compile(
    r"(?:不含|不包括|不包含|不支持|未包含|未涵盖|缺少)[^。；！？\n]+",
    re.IGNORECASE,
)


def check_core_term_coverage(
    core_terms: list[str],
    corpus_text: str,
) -> tuple[list[str], list[str], float]:
    """Check how many core business terms are covered by a candidate table's metadata corpus.

    - Strips explicit negation clauses (e.g. '不含情报/线索字段') so negated disclaimers never
      falsely count as coverage.
    - Exact substring match for 2-3 char terms (e.g. '情报' NEVER loosely matches '案情').
    - For 4+ char compound terms (e.g. '盗抢破案', '任务回复'), accept when >=2 non-overlapping
      2-char segments (covering >=50% of bigrams) appear in corpus_text.
    """
    if not core_terms:
        return [], [], 1.0
    stripped_corpus = _NEGATION_CLAUSE_RE.sub(" ", corpus_text)
    norm = re.sub(r"\s+", " ", stripped_corpus.lower())
    covered: list[str] = []
    missing: list[str] = []
    for term in core_terms:
        t = term.lower()
        if t in norm:
            covered.append(term)
            continue
        if len(t) >= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", t):
            # Split compound noun into 2-char halves/segments (step=2) and require all or >=2
            bgs = _overlapping_cjk_bigrams(t)
            matched_bgs = [bg for bg in bgs if bg in norm]
            even_segs = [t[i : i + 2] for i in range(0, len(t) - 1, 2)]
            matched_even = [seg for seg in even_segs if seg in norm]
            if len(matched_even) == len(even_segs) and even_segs:
                covered.append(term)
                continue
            if len(matched_bgs) >= 2 and (len(matched_bgs) / max(len(bgs), 1)) >= 0.5:
                covered.append(term)
                continue
        missing.append(term)
    ratio = len(covered) / len(core_terms)
    return covered, missing, round(ratio, 4)


def build_catalog_entry_corpus(
    entry: TableCatalogEntry,
    *,
    dataset: Dataset | None = None,
    metrics: list[Metric] | None = None,
    dimensions: list[Dimension] | None = None,
    rules: list[BusinessRule] | None = None,
    goldens: list[GoldenSQL] | None = None,
) -> str:
    """Assemble safe searchable metadata corpus for core business term coverage checks."""
    parts: list[str] = [
        entry.table_name,
        entry.display_name,
        entry.table_comment,
        entry.business_description,
        " ".join(str(a) for a in (entry.aliases_json or [])),
        " ".join(str(q) for q in (entry.sample_questions_json or [])),
    ]
    if not entry.no_egress:
        for col in entry.column_comments_json or []:
            if isinstance(col, dict):
                parts.append(str(col.get("name") or ""))
                parts.append(str(col.get("comment") or ""))
    if dataset is not None:
        parts.extend([dataset.code, dataset.name, dataset.source_table, dataset.description])
        if not dataset.no_egress:
            for col in dataset.columns_json or []:
                if isinstance(col, dict):
                    parts.append(str(col.get("name") or ""))
                    parts.append(str(col.get("comment") or col.get("description") or ""))
    for m in metrics or []:
        if m.is_active:
            parts.extend([m.code, m.name, m.description, *(m.synonyms_json or [])])
    for d in dimensions or []:
        if d.is_active:
            parts.extend([d.code, d.name, d.description, *(d.synonyms_json or [])])
    for r in rules or []:
        if r.is_active:
            parts.extend([r.code or "", r.title, *(r.triggers_json or [])])
    for g in goldens or []:
        if g.is_verified:
            parts.extend([g.code or "", g.question, *(g.variants_json or [])])
    return "\n".join(p for p in parts if p)


def build_dataset_only_corpus(
    ds: Dataset,
    *,
    metrics: list[Metric] | None = None,
    dimensions: list[Dimension] | None = None,
    rules: list[BusinessRule] | None = None,
    goldens: list[GoldenSQL] | None = None,
) -> str:
    """Fallback corpus builder when table_catalog_entries has not yet been synced."""
    parts: list[str] = [ds.code, ds.name, ds.source_table, ds.description]
    if not ds.no_egress:
        for col in ds.columns_json or []:
            if isinstance(col, dict):
                parts.append(str(col.get("name") or ""))
                parts.append(str(col.get("comment") or col.get("description") or ""))
    for m in metrics or []:
        if m.is_active:
            parts.extend([m.code, m.name, m.description, *(m.synonyms_json or [])])
    for d in dimensions or []:
        if d.is_active:
            parts.extend([d.code, d.name, d.description, *(d.synonyms_json or [])])
    for r in rules or []:
        if r.is_active:
            parts.extend([r.code or "", r.title, *(r.triggers_json or [])])
    for g in goldens or []:
        if g.is_verified:
            parts.extend([g.code or "", g.question, *(g.variants_json or [])])
    return "\n".join(p for p in parts if p)


@dataclass
class Stage1CatalogResult:
    """Result of Stage-1 unified table catalog retrieval and core-term coverage evaluation."""

    catalog_available: bool = False
    core_terms: list[str] = field(default_factory=list)
    catalog_hits: list[SemanticSearchHit] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    scoped_dataset_ids: set[uuid.UUID] | None = None
    unmodeled_matches: list[dict[str, Any]] = field(default_factory=list)
    gated_out_modeled: list[dict[str, Any]] = field(default_factory=list)
    channels: list[RetrievalChannelDiagnostic] = field(default_factory=list)
    entries_by_dataset_id: dict[uuid.UUID, TableCatalogEntry] = field(default_factory=dict)
    preferred_route: Literal["modeled", "unmodeled_cold_start", "clarify_scope", "fallback"] = (
        "fallback"
    )
    vector_status: str = "skipped"
    degradation_reason: str | None = None

    def to_trace_dict(self) -> dict[str, Any]:
        return {
            "catalog_available": self.catalog_available,
            "core_terms": list(self.core_terms),
            "preferred_route": self.preferred_route,
            "scoped_dataset_ids": (
                [str(did) for did in sorted(self.scoped_dataset_ids, key=str)]
                if self.scoped_dataset_ids is not None
                else None
            ),
            "stage1_candidates": self.candidates[:10],
            "unmodeled_matches": self.unmodeled_matches[:5],
            "gated_out_modeled": self.gated_out_modeled[:10],
            "vector_status": self.vector_status,
            "degradation_reason": self.degradation_reason,
            "channels": [c.model_dump(mode="json") for c in self.channels],
        }


async def run_stage1_catalog_retrieval(
    session: AsyncSession,
    *,
    question: str,
    tenant_id: uuid.UUID | None = None,
    domain_obj: Domain | None,
    allowed_domain_ids: set[uuid.UUID] | None,
    datasource_id: uuid.UUID | None,
    allowed_datasource_ids: set[uuid.UUID],
    allowed_dataset_ids: set[uuid.UUID] | None = None,
    settings: Settings | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    query_no_egress: bool = False,
) -> Stage1CatalogResult:
    """Stage 1: Three-channel RRF recall over table_catalog_entries + core-term coverage gate."""
    cfg = settings or get_settings()
    core_terms = extract_core_business_terms(question)
    res = Stage1CatalogResult(core_terms=core_terms)

    # Check if catalog has any active entries within the caller's authorized tenant & scope
    cat_stmt = select(TableCatalogEntry).where(TableCatalogEntry.is_active.is_(True))
    if tenant_id is not None:
        cat_stmt = cat_stmt.where(TableCatalogEntry.tenant_id == tenant_id)
    if datasource_id is not None:
        cat_stmt = cat_stmt.where(TableCatalogEntry.datasource_id == datasource_id)
    if allowed_dataset_ids is not None:
        cat_stmt = cat_stmt.where(TableCatalogEntry.dataset_id.in_(allowed_dataset_ids))
    if allowed_datasource_ids:
        cat_stmt = cat_stmt.where(TableCatalogEntry.datasource_id.in_(allowed_datasource_ids))
    else:
        return res
    if domain_obj is not None:
        cat_stmt = cat_stmt.where(TableCatalogEntry.domain_id == domain_obj.id)
    elif allowed_domain_ids is not None:
        if not allowed_domain_ids:
            return res
        cat_stmt = cat_stmt.where(TableCatalogEntry.domain_id.in_(allowed_domain_ids))

    all_entries = list((await session.execute(cat_stmt)).scalars().all())
    if not all_entries:
        return res

    # Cross-check live Dataset status so deactivated datasets never leak between syncs
    ds_ids = {e.dataset_id for e in all_entries if e.dataset_id is not None}
    datasets_map: dict[uuid.UUID, Dataset] = {}
    metrics_by_ds: dict[uuid.UUID, list[Metric]] = {}
    dims_by_ds: dict[uuid.UUID, list[Dimension]] = {}
    rules_by_ds: dict[uuid.UUID, list[BusinessRule]] = {}
    goldens_by_ds: dict[uuid.UUID, list[GoldenSQL]] = {}
    if ds_ids:
        ds_q = select(Dataset).where(Dataset.id.in_(ds_ids))
        m_q = select(Metric).where(Metric.dataset_id.in_(ds_ids), Metric.is_active.is_(True))
        d_q = select(Dimension).where(
            Dimension.dataset_id.in_(ds_ids), Dimension.is_active.is_(True)
        )
        r_q = select(BusinessRule).where(
            BusinessRule.dataset_id.in_(ds_ids), BusinessRule.is_active.is_(True)
        )
        g_q = select(GoldenSQL).where(
            GoldenSQL.dataset_id.in_(ds_ids), GoldenSQL.is_verified.is_(True)
        )
        if tenant_id is not None:
            ds_q = ds_q.where(Dataset.tenant_id == tenant_id)
            m_q = m_q.where(Metric.tenant_id == tenant_id)
            d_q = d_q.where(Dimension.tenant_id == tenant_id)
            r_q = r_q.where(BusinessRule.tenant_id == tenant_id)
            g_q = g_q.where(GoldenSQL.tenant_id == tenant_id)
        datasets_map = {d.id: d for d in (await session.execute(ds_q)).scalars().all()}
        for m in (await session.execute(m_q)).scalars():
            metrics_by_ds.setdefault(m.dataset_id, []).append(m)
        for dim in (await session.execute(d_q)).scalars():
            dims_by_ds.setdefault(dim.dataset_id, []).append(dim)
        for r in (await session.execute(r_q)).scalars():
            if r.dataset_id is not None:
                rules_by_ds.setdefault(r.dataset_id, []).append(r)
        for g in (await session.execute(g_q)).scalars():
            goldens_by_ds.setdefault(g.dataset_id, []).append(g)

    eligible_entries: list[TableCatalogEntry] = []
    for e in all_entries:
        if e.is_modeled:
            ds_obj = datasets_map.get(e.dataset_id) if e.dataset_id else None
            if ds_obj is None or not ds_obj.is_active:
                continue
            res.entries_by_dataset_id[ds_obj.id] = e
        eligible_entries.append(e)

    if not eligible_entries:
        return res

    res.catalog_available = True
    top_k = cfg.table_catalog_top_k
    search_resp = await hybrid_search(
        session,
        SemanticSearchRequest(
            query=question[:500],
            domain_id=domain_obj.id if domain_obj else None,
            entity_types=["table_catalog"],
            top_k=max(top_k, 10),
        ),
        allowed_domain_ids=allowed_domain_ids,
        tenant_id=tenant_id,
        datasource_id=datasource_id,
        allowed_datasource_ids=allowed_datasource_ids,
        allowed_dataset_ids=allowed_dataset_ids,
        settings=cfg,
        embedding_provider=embedding_provider,
        query_no_egress=bool(query_no_egress or (domain_obj and domain_obj.no_egress)),
        core_terms=core_terms,
    )
    res.catalog_hits = search_resp.hits
    res.channels = list(search_resp.channels)
    res.vector_status = search_resp.vector_status
    res.degradation_reason = search_resp.degradation_reason

    hit_by_id = {h.id: h for h in search_resp.hits}
    reliable_vec_thr = cfg.embedding_reliable_vector_threshold
    scored_rows: list[dict[str, Any]] = []

    for e in eligible_entries:
        h = hit_by_id.get(e.id)
        ds_obj = datasets_map.get(e.dataset_id) if (e.is_modeled and e.dataset_id) else None
        corpus = build_catalog_entry_corpus(
            e,
            dataset=ds_obj,
            metrics=metrics_by_ds.get(ds_obj.id) if ds_obj else None,
            dimensions=dims_by_ds.get(ds_obj.id) if ds_obj else None,
            rules=rules_by_ds.get(ds_obj.id) if ds_obj else None,
            goldens=goldens_by_ds.get(ds_obj.id) if ds_obj else None,
        )
        covered, missing, cov_ratio = check_core_term_coverage(core_terms, corpus)
        # Also evaluate direct lexical score on table name/comment/business_description/aliases
        # so unmodeled tables with exact term match are never missed even if vector was low.
        kw_extras = [
            e.table_name,
            e.table_comment,
            e.business_description,
            *(str(a) for a in (e.aliases_json or [])),
            *(str(q) for q in (e.sample_questions_json or [])),
        ]
        direct_kw, direct_reason, _ = _pure_keyword_score_detail(
            question, e.display_name or e.table_name, kw_extras
        )
        hit_score = h.score if h is not None else direct_kw
        ch_scores = (h.metadata.get("channel_scores") or {}) if h is not None else {}
        kw_s = float(ch_scores.get("keyword") or direct_kw)
        fz_s = float(ch_scores.get("fuzzy") or 0.0)
        vec_s = float(ch_scores.get("vector") or 0.0)
        has_high_conf = kw_s >= 0.40 or fz_s >= 0.45 or vec_s >= reliable_vec_thr

        qualified = f"{e.schema_name}.{e.table_name}" if e.schema_name else e.table_name
        row_info: dict[str, Any] = {
            "entry_id": str(e.id),
            "table_ref": qualified,
            "table_name": e.table_name,
            "schema_name": e.schema_name,
            "datasource_id": str(e.datasource_id),
            "dataset_id": str(e.dataset_id) if e.dataset_id else None,
            "dataset_code": ds_obj.code if ds_obj else None,
            "display_name": e.display_name or e.table_name,
            "table_comment": e.table_comment,
            "is_modeled": e.is_modeled,
            "score": round(hit_score, 4),
            "channel_scores": {
                "keyword": round(kw_s, 4),
                "fuzzy": round(fz_s, 4),
                "vector": round(vec_s, 4),
            },
            "match_reason": (
                str(h.metadata.get("match_reason")) if h is not None else direct_reason
            ),
            "covered_terms": covered,
            "missing_terms": missing,
            "coverage_ratio": cov_ratio,
            "high_confidence_semantic": has_high_conf,
        }
        if h is not None or cov_ratio > 0 or direct_kw >= 0.15:
            scored_rows.append(row_info)

    # Sort: highest coverage first, then modeled preference on equal coverage, then score
    scored_rows.sort(
        key=lambda r: (
            -float(r["coverage_ratio"]),
            -(1 if r["is_modeled"] else 0),
            -float(r["score"]),
            str(r["table_ref"]),
        )
    )
    res.candidates = scored_rows[:top_k]

    modeled_rows = [r for r in scored_rows if r["is_modeled"]]
    unmodeled_rows = [r for r in scored_rows if not r["is_modeled"]]

    passing_modeled: list[dict[str, Any]] = []
    for mr in modeled_rows:
        if core_terms and float(mr["coverage_ratio"]) == 0.0 and not mr["high_confidence_semantic"]:
            mr["gated_out"] = True
            mr["gate_reason"] = (
                f"核心业务词零覆盖（未覆盖: {', '.join(mr['missing_terms'])}）且缺乏高置信语义证据"
            )
            res.gated_out_modeled.append(mr)
        else:
            mr["gated_out"] = False
            passing_modeled.append(mr)

    covering_unmodeled = [
        ur for ur in unmodeled_rows if core_terms and float(ur["coverage_ratio"]) > 0.0
    ]
    res.unmodeled_matches = covering_unmodeled[:5]

    best_modeled_cov = max((float(r["coverage_ratio"]) for r in passing_modeled), default=0.0)
    best_unmodeled_cov = max((float(r["coverage_ratio"]) for r in covering_unmodeled), default=0.0)

    if passing_modeled and (not core_terms or best_modeled_cov >= best_unmodeled_cov):
        scoped_limit = cfg.table_catalog_scoped_dataset_limit
        res.scoped_dataset_ids = {
            uuid.UUID(str(r["dataset_id"]))
            for r in passing_modeled[:scoped_limit]
            if r.get("dataset_id")
        }
        res.preferred_route = "modeled"
    elif covering_unmodeled:
        # Unmodeled physical table strictly out-covers modeled datasets
        res.scoped_dataset_ids = set()
        res.preferred_route = "unmodeled_cold_start"
    elif res.gated_out_modeled:
        # Modeled tables exist but none covers the core business terms
        res.scoped_dataset_ids = set()
        res.preferred_route = "clarify_scope"
    else:
        res.scoped_dataset_ids = None
        res.preferred_route = "fallback"

    return res
