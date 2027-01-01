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
from app.modules.access.engine import fields, restricted_columns_by_dataset
from app.modules.catalog_policy import (
    ambiguous_datasets,
    bound_to,
    column_terms,
    permitted_columns,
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
        "状态",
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
    "列表",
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


def business_label(label: str, *identifiers: str, fallback: str = "业务数据集") -> str:
    """Only a standalone Chinese alias is displayable in a clarification."""
    label = label.strip()
    if re.fullmatch(r"[一-鿿]{2,40}", label) and not any(i and i in label for i in identifiers):
        return label
    return fallback


def build_catalog_entry_corpus(
    entry: TableCatalogEntry,
    *,
    dataset: Dataset | None = None,
    allowed_columns: set[str] | None = None,
    denied_columns: set[str] | None = None,
    inventory_complete: bool | None = None,
) -> str:
    """Assemble safe searchable metadata corpus for core business term coverage checks."""
    from app.modules.catalog_policy import field_names, physical_inventory, safe_text

    allowed = allowed_columns or set()
    allowed_cf = {c.casefold() for c in allowed}
    phys_names, phys_complete = physical_inventory(entry)
    parts: list[str] = [entry.table_name]
    if dataset is not None:
        denied_in = {c.casefold() for c in (denied_columns or set())}
        allowed_cf = {c.casefold() for c in allowed} - denied_in
        denied = (denied_in | phys_names | field_names(dataset)) - allowed_cf
        complete = (
            phys_complete if inventory_complete is None else (phys_complete and inventory_complete)
        )
        parts.extend([dataset.code, dataset.source_table])
        if not (entry.no_egress or dataset.no_egress):
            for text in (entry.display_name, dataset.name):
                cleaned = safe_text(text, denied, True)
                if cleaned:
                    parts.append(cleaned)
            for text in (
                entry.table_comment,
                entry.business_description,
                *(str(a) for a in (entry.aliases_json or [])),
                dataset.description,
            ):
                cleaned = safe_text(text, denied, complete)
                if cleaned:
                    parts.append(cleaned)
            for col in [*(entry.column_comments_json or []), *(dataset.columns_json or [])]:
                if not isinstance(col, dict):
                    continue
                cname = str(col.get("name") or "").strip()
                if not cname or cname.casefold() not in allowed_cf:
                    continue
                parts.append(cname)
                comment = safe_text(
                    str(col.get("comment") or col.get("description") or ""),
                    denied,
                    complete,
                )
                if comment:
                    parts.append(comment)
    elif not entry.no_egress:
        denied = {c.casefold() for c in (denied_columns or set())}
        for text in (
            entry.display_name,
            entry.table_comment,
            entry.business_description,
            *(str(a) for a in (entry.aliases_json or [])),
        ):
            cleaned = safe_text(text, denied, True) if denied else text
            if cleaned:
                parts.append(cleaned)
    return "\n".join(p for p in parts if p)


def build_dataset_only_corpus(
    ds: Dataset,
    *,
    allowed_columns: set[str] | None = None,
    metrics: list[Metric] | None = None,
    dimensions: list[Dimension] | None = None,
    rules: list[BusinessRule] | None = None,
    goldens: list[GoldenSQL] | None = None,
) -> str:
    """Fallback corpus builder when table_catalog_entries has not yet been synced."""
    parts: list[str] = [ds.code, ds.name, ds.source_table, ds.description]
    if not ds.no_egress:
        parts.extend(column_terms(ds.columns_json or [], allowed_columns or set()))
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
    scoped_rows: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    catalog_hits: list[SemanticSearchHit] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    scoped_dataset_ids: set[uuid.UUID] | None = None
    unmodeled_matches: list[dict[str, Any]] = field(default_factory=list)
    gated_out_modeled: list[dict[str, Any]] = field(default_factory=list)
    channels: list[RetrievalChannelDiagnostic] = field(default_factory=list)
    entries_by_dataset_id: dict[uuid.UUID, TableCatalogEntry] = field(default_factory=dict)
    safe_corpora_by_dataset_id: dict[uuid.UUID, str] = field(default_factory=dict)
    safe_allowed_columns_by_dataset_id: dict[uuid.UUID, set[str]] = field(default_factory=dict)
    safe_denied_columns_by_dataset_id: dict[uuid.UUID, set[str]] = field(default_factory=dict)
    inventory_complete_by_dataset_id: dict[uuid.UUID, bool] = field(default_factory=dict)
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
    entity_terms: list[str] | None = None,
    grants: dict[uuid.UUID, set[str]] | None = None,
) -> Stage1CatalogResult:
    """Stage 1: Three-channel RRF recall over table_catalog_entries + core-term coverage gate."""
    cfg = settings or get_settings()
    core_terms = entity_terms if entity_terms is not None else extract_core_business_terms(question)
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
        if allowed_domain_ids is not None and domain_obj.id not in allowed_domain_ids:
            return res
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
    if ds_ids:
        ds_q = (
            select(Dataset)
            .join(Domain, Domain.id == Dataset.domain_id)
            .where(
                Dataset.id.in_(ds_ids),
                Dataset.is_active.is_(True),
                Domain.is_active.is_(True),
                Domain.tenant_id == Dataset.tenant_id,
            )
        )
        if tenant_id is not None:
            ds_q = ds_q.where(Dataset.tenant_id == tenant_id)
        datasets_map = {d.id: d for d in (await session.execute(ds_q)).scalars()}

    from app.modules.access.engine import extract_column_names
    from app.modules.catalog_policy import field_names, physical_inventory, safe_text

    sensitive_by_ds: dict[uuid.UUID, set[str]] = {did: set() for did in datasets_map}
    if datasets_map:
        dim_q = select(Dimension).where(
            Dimension.dataset_id.in_(list(datasets_map)),
            Dimension.is_active.is_(True),
        )
        if tenant_id is not None:
            dim_q = dim_q.where(Dimension.tenant_id == tenant_id)
        for dim in (await session.execute(dim_q)).scalars():
            if dim.tenant_id == datasets_map[dim.dataset_id].tenant_id and (
                dim.is_sensitive or dim.no_egress
            ):
                extracted = extract_column_names(dim.column_expr)
                if extracted is None:
                    sensitive_by_ds[dim.dataset_id].update(
                        field_names(datasets_map[dim.dataset_id])
                    )
                else:
                    sensitive_by_ds[dim.dataset_id].update(extracted)

    ambiguous = await ambiguous_datasets(session, tenant_id)
    if grants is None:
        restricted = await restricted_columns_by_dataset(
            session, tenant_id=tenant_id, dataset_ids=list(ds_ids)
        )
        grants = {
            did: {n for n in fields(ds) if n.casefold() not in restricted.get(did, set())}
            for did, ds in datasets_map.items()
        }
    else:
        restricted = await restricted_columns_by_dataset(
            session, tenant_id=tenant_id, dataset_ids=list(ds_ids)
        )
    eligible_entries: list[TableCatalogEntry] = []
    for e in all_entries:
        if e.is_modeled != (e.dataset_id is not None):
            continue
        if e.is_modeled:
            ds_obj = datasets_map.get(e.dataset_id) if e.dataset_id else None
            if ds_obj is None or ds_obj.id in ambiguous or not bound_to(e, ds_obj):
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
        query_no_egress=bool(
            query_no_egress
            or (domain_obj and domain_obj.no_egress)
            or any(e.no_egress for e in eligible_entries)
        ),
        core_terms=core_terms,
        grants=grants,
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
        # Asset text and cross-column comments must not confer entity coverage via restricted names.
        if ds_obj is not None:
            raw_allowed = permitted_columns(ds_obj, grants.get(ds_obj.id, set()))
            sens_cols = sensitive_by_ds.get(ds_obj.id, set())
            restricted_cols = restricted.get(ds_obj.id, set())
            allowed = {
                c
                for c in raw_allowed
                if c.casefold() not in sens_cols and c.casefold() not in restricted_cols
            }
            allowed_cf = {c.casefold() for c in allowed}
            phys_names, phys_complete = physical_inventory(e)
            denied_cols = (phys_names | field_names(ds_obj) | restricted_cols | sens_cols) - (
                allowed_cf
            )
            denied_cols |= sens_cols | restricted_cols
            no_eg_entry = bool(e.no_egress or ds_obj.no_egress)
            safe_display = "" if no_eg_entry else safe_text(e.display_name, denied_cols, True)
            safe_comment = (
                "" if no_eg_entry else safe_text(e.table_comment, denied_cols, phys_complete)
            )
            safe_desc = (
                "" if no_eg_entry else safe_text(e.business_description, denied_cols, phys_complete)
            )
            safe_aliases = (
                []
                if no_eg_entry
                else [
                    a
                    for raw in (e.aliases_json or [])
                    if (a := safe_text(str(raw), denied_cols, phys_complete))
                ]
            )
            safe_ds_name = "" if no_eg_entry else safe_text(ds_obj.name, denied_cols, True)
            corpus = build_catalog_entry_corpus(
                e,
                dataset=ds_obj,
                allowed_columns=allowed,
                denied_columns=denied_cols,
                inventory_complete=phys_complete,
            )
            res.safe_corpora_by_dataset_id[ds_obj.id] = corpus
            res.safe_allowed_columns_by_dataset_id[ds_obj.id] = set(allowed)
            res.safe_denied_columns_by_dataset_id[ds_obj.id] = set(denied_cols)
            res.inventory_complete_by_dataset_id[ds_obj.id] = phys_complete
        else:
            allowed = set()
            no_eg_entry = bool(e.no_egress)
            safe_display = "" if no_eg_entry else e.display_name
            safe_comment = "" if no_eg_entry else e.table_comment
            safe_desc = "" if no_eg_entry else e.business_description
            safe_aliases = [] if no_eg_entry else [str(a) for a in (e.aliases_json or [])]
            safe_ds_name = ""
            corpus = build_catalog_entry_corpus(e, dataset=None, allowed_columns=set())
        covered, missing, cov_ratio = check_core_term_coverage(core_terms, corpus)
        # Also evaluate direct lexical score on sanitized table name/comment/description/aliases
        # so unmodeled tables with exact term match are never missed even if vector was low.
        kw_extras = [
            e.table_name,
            safe_comment,
            safe_desc,
            *safe_aliases,
        ]
        direct_kw, direct_reason, _ = _pure_keyword_score_detail(
            question, safe_display or e.table_name, kw_extras
        )
        hit_score = h.score if h is not None else direct_kw
        ch_scores = (h.metadata.get("channel_scores") or {}) if h is not None else {}
        kw_s = float(ch_scores.get("keyword", direct_kw))
        fz_s = float(ch_scores.get("fuzzy") or 0.0)
        vec_s = float(ch_scores.get("vector") or 0.0)
        has_high_conf = kw_s >= 0.40 or fz_s >= 0.45 or vec_s >= reliable_vec_thr

        labels = [safe_display, e.table_name, safe_comment, *safe_aliases]
        if safe_ds_name:
            labels.append(safe_ds_name)
        role = (
            "bridge"
            if re.search(
                r"(?:^|[ _])(?:rel|relation|bridge|map|xref)_|关系表|关联表|桥表|映射表",
                " ".join(labels),
                re.I,
            )
            else "entity"
        )
        # Keep the RRF score intact. Empty queries have vacuous coverage, never evidence.
        quality = 0.0
        for label in labels:
            stem = re.sub(r"(?:主表|基础表|关系表|关联表|表)$", "", label.casefold())
            matched = sum(len(t) for t in covered if t in stem)
            quality = max(quality, min(1.0, matched / max(len(stem), 1)))
        reason = str(h.metadata.get("match_reason") or "none") if h else direct_reason
        score = hit_score
        if not core_terms:
            cov_ratio = 0.0
        if covered:
            reliable = 0.0 if h and h.metadata.get("weak_vector_only") else hit_score
            score = 0.72 * cov_ratio + 0.22 * quality + 0.06 * reliable
            reason = "core_name" if quality else "core_metadata"

        qualified = f"{e.schema_name}.{e.table_name}" if e.schema_name else e.table_name
        row_info: dict[str, Any] = {
            "entry_id": str(e.id),
            "table_ref": qualified,
            "table_name": e.table_name,
            "schema_name": e.schema_name,
            "datasource_id": str(e.datasource_id),
            "dataset_id": str(e.dataset_id) if e.dataset_id else None,
            "dataset_code": ds_obj.code if ds_obj else None,
            "display_name": business_label(
                safe_display or safe_ds_name,
                e.table_name,
                ds_obj.code if ds_obj else "",
            ),
            "table_role": role,
            "name_quality": round(quality, 4),
            "keyword_score": round(kw_s, 4),
            "fuzzy_score": round(fz_s, 4),
            "vector_score": round(vec_s, 4),
            "fused_score": round(hit_score, 4),
            "is_modeled": e.is_modeled,
            "score": round(score, 4),
            "channel_scores": {
                "keyword": round(kw_s, 4),
                "fuzzy": round(fz_s, 4),
                "vector": round(vec_s, 4),
            },
            "match_reason": reason,
            "covered_terms": covered,
            "missing_terms": missing,
            "coverage_ratio": cov_ratio,
            "high_confidence_semantic": has_high_conf,
        }
        if e.is_modeled or h is not None or cov_ratio > 0 or direct_kw >= 0.15:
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
        if core_terms and float(mr["coverage_ratio"]) == 0.0:
            mr["gated_out"] = True
            mr["gate_reason"] = (
                f"核心业务词零覆盖（未覆盖: {', '.join(mr['missing_terms'])}），须经精确资产绑定"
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
        res.scoped_rows = {uuid.UUID(r["dataset_id"]): r for r in passing_modeled[:scoped_limit]}
        res.scoped_dataset_ids = set(res.scoped_rows)
        res.preferred_route = "modeled"
    elif covering_unmodeled:
        # Unmodeled physical table strictly out-covers modeled datasets
        res.scoped_dataset_ids = set()
        res.preferred_route = "unmodeled_cold_start"
    elif res.gated_out_modeled or (core_terms and res.entries_by_dataset_id):
        # Modeled tables exist but none covers the core business terms
        res.scoped_dataset_ids = set()
        res.preferred_route = "clarify_scope"
    else:
        res.scoped_dataset_ids = None
        res.preferred_route = "fallback"

    return res
