"""Local-only entity retrieval, reverse lookup and context arbitration."""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from sqlalchemy import func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequestError
from app.db.models.semantic import Dimension
from app.db.models.semantic import DimensionValueEntry as Entry
from app.modules.nl2sql.contracts import (
    ClarificationEvent,
    ClarificationOption,
    DimensionBinding,
    SemanticFilter,
    SemanticQuerySpec,
)
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle
from app.modules.semantic.dimensions import enum_terms, normalize, preferred
from app.modules.semantic.retrieval import trigram_similarity

_MODEL_QUALIFIERS = frozenset(
    {"max", "plus", "mini", "ultra", "se", "lite", "air", "pro", "fold", "flip"}
)
_ACCESSORY_KEYWORDS: tuple[str, ...] = (
    "保护壳",
    "手机壳",
    "保护套",
    "钢化膜",
    "镜头膜",
    "贴膜",
    "保护膜",
    "壳",
    "膜",
    "充电器",
    "充电宝",
    "充电线",
    "数据线",
    "支架",
    "卡针",
    "挂绳",
    "表带",
    "耳机套",
    "适配器",
    "转接头",
    "收纳包",
    "清洁布",
    "case",
    "cover",
    "protector",
    "cable",
    "charger",
    "strap",
    "adapter",
    "sleeve",
)
_MAX_SILENT_CONTAINS_MATCHES = 10


def _classify_contains_noise(term: str, values: list[str]) -> tuple[list[str], list[str]]:
    """Separate core entity variants from derivative models (e.g. Max) and accessories."""
    t = normalize(term)
    t_tokens = set(re.findall(r"[a-z]+", t))
    clean: list[str] = []
    noisy: list[str] = []
    for raw in values:
        v = normalize(raw)
        is_accessory = any(kw in v and kw not in t for kw in _ACCESSORY_KEYWORDS)
        after = v.partition(t)[2].lstrip(" -_/")
        next_word = re.match(r"([a-z]+)", after)
        is_other_model = bool(
            next_word
            and next_word.group(1) in _MODEL_QUALIFIERS
            and next_word.group(1) not in t_tokens
        )
        if is_accessory or is_other_model:
            noisy.append(raw)
        else:
            clean.append(raw)
    return clean, noisy


def _apply_contains_policy(
    dim: Dimension, term: str, values: list[str]
) -> tuple[Literal["eq", "in", "contains"], Any, str | None] | None:
    """Return (op, value, note) or None when clarification is required."""
    clean, noisy = _classify_contains_noise(term, values)
    if clean and noisy:
        if len(clean) == 1:
            return (
                "eq",
                clean[0],
                f"{dim.name}已收紧至 1 个主体项（排除 {len(noisy)} 个衍生/配件项）",
            )
        if len(clean) <= _MAX_SILENT_CONTAINS_MATCHES:
            return (
                "in",
                clean,
                f"{dim.name}已收紧至 {len(clean)} 个主体项（排除 {len(noisy)} 个衍生/配件项）",
            )
        return None
    if len(values) > _MAX_SILENT_CONTAINS_MATCHES:
        return None
    return ("contains", term, f"{dim.name}已按包含匹配聚合（共 {len(values)} 项）")


async def indexed_terms(
    session: AsyncSession,
    text: str,
    ids: list[uuid.UUID] | None = None,
    *,
    tenant_id: uuid.UUID,
) -> list[tuple[uuid.UUID, str, str]]:
    """Reverse lookup scoped strictly to a single tenant."""
    query = normalize(text)
    stmt = select(
        Entry.dimension_id, Entry.canonical_value, Entry.normalized_value, Entry.aliases_json
    ).where(Entry.tenant_id == tenant_id)
    if ids is not None:
        if not ids:
            return []
        stmt = stmt.where(Entry.dimension_id.in_(ids))
    if session.get_bind().dialect.name == "postgresql":
        stmt = stmt.where(
            or_(
                func.strpos(query, Entry.normalized_value) > 0,
                func.jsonb_array_length(Entry.aliases_json) > 0,
            )
        )
    found = []
    for dim_id, canonical, norm, aliases in await session.execute(stmt):
        for term in [norm, *map(normalize, aliases)]:
            if term and term in query:
                found.append((dim_id, term, canonical))
    return found


async def candidates(
    session: AsyncSession, dim: Dimension, term: str
) -> tuple[list[str], list[str]]:
    """Return confident matches separately from non-executable suggestions."""
    key = normalize(term)
    if not key:
        return [], []
    base = select(
        Entry.canonical_value, Entry.normalized_value, Entry.hit_weight, Entry.aliases_json
    ).where(Entry.tenant_id == dim.tenant_id, Entry.dimension_id == dim.id)
    pg = session.get_bind().dialect.name == "postgresql"
    if pg:
        score = func.similarity(Entry.normalized_value, key)
        substring = Entry.normalized_value.contains(key, autoescape=True)
        stmt = (
            base.add_columns(score)
            .where(
                or_(
                    substring,
                    Entry.normalized_value.bool_op("%")(key),
                )
            )
            .order_by(
                (Entry.normalized_value == key).desc(),
                substring.desc(),
                score.desc(),
                Entry.hit_weight.desc(),
                Entry.canonical_value,
            )
            .limit(50)
        )
        rows = list((await session.execute(stmt)).all())
        # Keep the trigram predicates indexable. Resolve aliases independently of the Top-K.
        alias = func.jsonb_array_elements_text(Entry.aliases_json).table_valued("value")
        aliases_query = (
            select(alias.c.value).where(func.lower(alias.c.value) == key).correlate(Entry)
        )
        rows.extend(
            (
                await session.execute(
                    base.add_columns(score).where(aliases_query.exists()).limit(10)
                )
            ).all()
        )
        if not rows:
            rows = list(
                (
                    await session.execute(
                        base.add_columns(score)
                        .order_by(score.desc(), Entry.canonical_value)
                        .limit(5)
                    )
                ).all()
            )
    else:
        rows = list((await session.execute(base.add_columns(literal(0.0)))).all())
    ranked = []
    seen: set[str] = set()
    for row in rows:
        value, norm, weight, aliases, similarity = cast(
            tuple[str, str, int, list[str], float], tuple(row)
        )
        if value in seen:
            continue
        seen.add(value)
        exact = key == norm or key in map(normalize, aliases)
        ranked.append(
            (
                exact,
                key in norm,
                float(similarity) if pg else trigram_similarity(key, norm),
                weight,
                value,
            )
        )
    ranked.sort(reverse=True)
    exact_values = [v for exact, _, _, _, v in ranked if exact]
    contains = [v for _, sub, _, _, v in ranked if sub]
    nearest = [r[-1] for r in ranked[:5]]
    if exact_values or contains:
        return (exact_values or contains)[:50], nearest
    if ranked and ranked[0][2] >= 0.6 and (len(ranked) == 1 or ranked[0][2] - ranked[1][2] >= 0.1):
        return nearest[:1], nearest
    return [], nearest


def field_names(d: Dimension) -> list[str]:
    return [d.name, d.code, *[s for s in d.synonyms_json or [] if "=" not in s]]


def contextual_choice(
    dims: list[Dimension],
    term: str,
    question: str,
    history: list[dict[str, str]],
    bundle: ResolvedDatasetBundle,
) -> Dimension | None:
    def unique(hits: list[Dimension]) -> Dimension | None:
        return hits[0] if len(hits) == 1 else None

    def explicit(text: str) -> Dimension | None:
        return unique([d for d in dims if any(normalize(s) in text for s in field_names(d) if s)])

    current = explicit(question.replace(term, " "))
    if current:
        return current
    cooccurring = unique(
        [
            d
            for d in dims
            if any(normalize(s) not in term and normalize(s) in question for s in enum_terms(d))
        ]
    )
    if cooccurring:
        return cooccurring
    for g in bundle.golden_sqls:
        if (
            not g.is_verified
            or g.status != "verified"
            or question not in {normalize(q) for q in [g.question, *(g.variants_json or [])]}
        ):
            continue
        fields = {
            f.get("field") for f in (g.spec_json or {}).get("filters", []) if isinstance(f, dict)
        }
        match = unique(
            [
                d
                for d in dims
                if d.code in fields
                or d.column_expr in fields
                or re.search(
                    r"(?<!\w)" + re.escape(d.column_expr) + r"""["' ]*\s*(?:=|in\b|like\b)""",
                    g.sql_text,
                    re.I,
                )
            ]
        )
        if match:
            return match
    for m in reversed(history):
        if m.get("dataset_id") and m["dataset_id"] != str(bundle.dataset.id):
            continue
        prior = explicit(normalize(m["content"]))
        if prior:
            return prior
    return None


def fragments(question: str, bundle: ResolvedDatasetBundle, dim: Dimension) -> list[str]:
    """Likely partial names, including unquoted Chinese names beside a field or metric."""
    text = question
    for word in sorted(
        {normalize(v) for m in bundle.metrics for v in [m.code, m.name, *(m.synonyms_json or [])]},
        key=len,
        reverse=True,
    ):
        if word:
            text = text.replace(word, " ")
    pieces = re.findall(r"""[“"‘']([^”"’']{1,128})[”"’']""", text)
    pieces += re.findall(r"[a-z][a-z0-9._%+-]*(?:\s+[a-z0-9._%+-]+)*", text)
    for name in field_names(dim):
        if name:
            parts = text.partition(normalize(name))
            if parts[1]:
                pieces.append(
                    re.split(r"[，。？,?的按]", parts[2].strip(), maxsplit=1)[0].lstrip("为是：: ")
                )
    pieces.append(
        re.sub(r"^(请问|查询|查看|看看|统计|近\d+天|上月|本月|今天|昨天|\s)+", "", text).strip(
            " 的？?"
        )
    )
    return list(
        dict.fromkeys(
            p.strip() for p in pieces if 1 < len(p.strip()) <= 128 and p.strip() in question
        )
    )


@dataclass
class Choice:
    term: str
    dim: Dimension
    predicate: SemanticFilter
    contenders: dict[Dimension, str]
    alternatives: list[tuple[Dimension, str]] = field(default_factory=list)


@dataclass
class Resolution:
    choices: list[Choice] = field(default_factory=list)
    card: ClarificationEvent | None = None
    notes: list[str] = field(default_factory=list)

    def apply(self, spec: SemanticQuerySpec, literals: dict[str, str]) -> None:
        """A confirmed binding overrides planner guesses, even when the planner omitted it."""
        for choice in self.choices:
            sources = {choice.term, normalize(str(choice.predicate.value))}
            sources.update(normalize(v) for v in choice.contenders.values())
            fields = {
                name.casefold()
                for d in choice.contenders
                for name in [d.code, d.column_expr.split(".")[-1]]
            }
            placeholders = set()
            for token, value in list(literals.items()):
                if normalize(value) == choice.term:
                    placeholders.add(normalize(token))
                    del literals[token]
            kept = []
            for f in spec.filters:
                vals = f.value if isinstance(f.value, list) else [f.value]
                matched = placeholders
                if f.field.split(".")[-1].casefold() in fields:
                    matched = matched | sources
                remains = [v for v in vals if normalize(str(v).strip("%")) not in matched]
                if len(remains) == len(vals):
                    kept.append(f)
                elif f.op not in {"eq", "like", "contains", "in"}:
                    raise BadRequestError("请明确实体筛选方式", code="ENTITY_FILTER_AMBIGUOUS")
                elif remains:
                    f.value = remains
                    kept.append(f)
            # Several named values on one axis are a union, not mutually exclusive ANDs.
            same = next(
                (f for f in kept if f.field == choice.dim.code and f.op in {"eq", "in"}), None
            )
            if same and choice.predicate.op == "eq" and not choice.alternatives:
                prior = same.value if isinstance(same.value, list) else [same.value]
                same.op = "in"
                same.value = list(dict.fromkeys([*prior, choice.predicate.value]))
                spec.filters = kept
            else:
                spec.filters = [*kept, choice.predicate]
        if len(spec.filters) > 30:
            raise BadRequestError("实体筛选条件过多", code="TOO_MANY_ENTITY_FILTERS")


def entity_card(
    dim: Dimension, term: str, values: list[str], nearest: list[str], hidden: bool
) -> ClarificationEvent:
    options = (
        []
        if hidden
        else [
            ClarificationOption(
                label=v[:120],
                value=str(i),
                binding=DimensionBinding(dimension=dim.code, term=term, canonical_value=v),
            )
            for i, v in enumerate((values or nearest)[:10])
        ]
    )
    text = f"{dim.name}匹配到多个值" if values else f"未匹配到{dim.name}"
    text += "，请选择具体值。" if options else "，请补充准确名称或联系管理员同步索引。"
    return ClarificationEvent(
        kind="entity" if values else "unmatched", question=text, options=options
    )


async def resolve_entities(
    session: AsyncSession,
    bundle: ResolvedDatasetBundle,
    question: str,
    history: list[dict[str, str]],
    bindings: list[DimensionBinding],
) -> Resolution:
    result = Resolution()
    q = normalize(question)
    dims = {d.id: d for d in bundle.dimensions if d.is_active}
    opened = [d for d in dims.values() if d.value_mode == "open_entity"]
    matches: dict[str, dict[Dimension, str]] = {}
    for d in dims.values():
        if d.value_mode == "enum":
            for raw, value in enum_terms(d).items():
                if (word := normalize(raw)) and word in q:
                    matches.setdefault(word, {})[d] = value
    for did, word, value in await indexed_terms(
        session, q, [d.id for d in opened], tenant_id=bundle.datasource.tenant_id
    ):
        matches.setdefault(word, {})[dims[did]] = value
    # Look for a substring shared by multiple SKUs, even if no complete SKU was mentioned.
    for dim in opened:
        if any(dim in values for values in matches.values()):
            continue
        explicit = any(normalize(s) in q for s in field_names(dim) if s)
        parts = fragments(q, bundle, dim)[:8]
        for part in parts:
            if any(part == normalize(s) for d in dims.values() for s in field_names(d)):
                continue
            values, _ = await candidates(session, dim, part)
            if values:
                matches.setdefault(part, {})[dim] = part
                break
            if (
                explicit
                and part not in matches
                and (
                    re.search("[a-z]", part)
                    or f"“{part}”" in q
                    or any(
                        re.search(
                            re.escape(normalize(name)) + r"\s*[为是:：]?\s*" + re.escape(part), q
                        )
                        for name in field_names(dim)
                        if name
                    )
                )
                and not re.fullmatch(r"(?:排名|销量|趋势|对比|销售|汇总|分布|明细|top\s*\d+)", part)
            ):
                matches.setdefault(part, {})[dim] = part
                break
    remaining = q
    for term, hit_map in sorted(matches.items(), key=lambda item: -len(item[0])):
        if term not in remaining:
            continue
        remaining = remaining.replace(term, " ")
        # Filter CLS-denied dimensions BEFORE building any clarification card
        # so denied dimension names, codes, and bindings never leak.
        hits = [d for d in hit_map if not _is_dim_cls_denied(bundle, d)]
        if not hits:
            continue
        binding = next((b for b in reversed(bindings) if normalize(b.term) == term), None)
        chosen = next((d for d in hits if binding and d.code == binding.dimension), None)
        alternatives = []
        if len(hits) > 1:
            chosen = chosen or contextual_choice(hits, term, q, history, bundle)
            if not chosen:
                chosen = preferred(hits)
                if chosen:
                    alternatives = [(d, hit_map[d]) for d in hits if d != chosen]
                else:
                    result.card = ClarificationEvent(
                        kind="dimension",
                        question=f"“{term[:100]}”有多种含义，您想按哪个口径筛选？",
                        options=[
                            ClarificationOption(
                                label=f"{d.name} · {d.description or '按' + d.name + '筛选'}"[:120],
                                value=d.code,
                                binding=DimensionBinding(term=term, dimension=d.code),
                            )
                            for d in hits
                        ],
                    )
                    return result
            result.notes.append(f"已按{chosen.name}筛选")
        else:
            chosen = hits[0]
            if chosen.value_mode != "open_entity":
                continue
        value = hit_map[chosen]
        pred = SemanticFilter(field=chosen.code, op="eq", value=value)
        if chosen.value_mode == "open_entity":
            values, near = await candidates(session, chosen, term)
            if (
                binding
                and binding.dimension == chosen.code
                and binding.canonical_value in (values or near)
            ):
                pred.value = binding.canonical_value
            elif len(values) == 1:
                pred.value = values[0]
            elif (
                len(values) > 1
                and chosen.multi_match_policy == "contains"
                and all(term in normalize(v) for v in values)
            ):
                policy = _apply_contains_policy(chosen, term, values)
                if policy is None:
                    hidden = hide_candidates(bundle, chosen)
                    clean, _ = _classify_contains_noise(term, values)
                    result.card = entity_card(chosen, term, clean or values, near, hidden)
                    return result
                pred.op, pred.value, note = policy
                if note:
                    result.notes.append(note)
            else:
                hidden = hide_candidates(bundle, chosen)
                result.card = entity_card(chosen, term, values, near, hidden)
                return result
        result.choices.append(Choice(term, chosen, pred, hit_map, alternatives))
    return result


def _is_dim_cls_denied(bundle: ResolvedDatasetBundle, dim: Dimension) -> bool:
    """Return True if dim references any CLS-denied column (or fails AST parsing)."""
    from app.modules.access.engine import extract_column_names

    cols = extract_column_names(dim.column_expr)
    if cols is None:
        return True
    return any(r.action == "deny" and r.column_name.casefold() in cols for r in bundle.cls_rules)


def hide_candidates(bundle: ResolvedDatasetBundle, dim: Dimension) -> bool:
    from app.modules.access.engine import extract_column_names

    if dim.is_sensitive or bool(bundle.rls_rules):
        return True
    cols = extract_column_names(dim.column_expr)
    if cols is None:
        return True
    return any(r.action != "allow" and r.column_name.casefold() in cols for r in bundle.cls_rules)


async def mask_messages(
    session: AsyncSession, bundle: ResolvedDatasetBundle, messages: list[dict[str, Any]]
) -> None:
    """Cover user and history text as well as schema comments, rules and Golden examples."""
    private = {
        normalize(v)
        for d in bundle.dimensions
        if d.no_egress
        or d.is_sensitive
        or d.value_mode == "open_entity"
        or len(d.enum_values_json or []) > 50
        for v in enum_terms(d)
    }
    # Decode JSON first, so quotes or backslashes in business names cannot defeat masking.
    decoded = []

    def flatten(node: Any) -> list[str]:
        if isinstance(node, dict):
            return [v for x in node.values() for v in flatten(x)]
        if isinstance(node, list):
            return [v for x in node for v in flatten(x)]
        return [node] if isinstance(node, str) else []

    for m in messages:
        try:
            decoded.append(json.loads(m["content"]))
        except ValueError:
            decoded.append(m["content"])
    text = "\n".join(flatten(decoded))
    private.update(
        t for _, t, _ in await indexed_terms(session, text, tenant_id=bundle.datasource.tenant_id)
    )
    normalized = normalize(text)
    terms = sorted((t for t in private if t and t in normalized), key=len, reverse=True)
    if not terms:
        return
    pattern = re.compile("|".join(re.escape(t).replace(r"\ ", r"\s+") for t in terms), re.I)

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            masked = pattern.sub("[本地值]", unicodedata.normalize("NFKC", value))
            if any(t in normalize(masked) for t in terms if len(t) > 1):
                return "[本地值]"
            return masked
        if isinstance(value, list):
            return [clean(x) for x in value]
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        return value

    for m, obj in zip(messages, decoded, strict=True):
        m["content"] = (
            clean(obj) if isinstance(obj, str) else json.dumps(clean(obj), ensure_ascii=False)
        )


async def align_planned(
    session: AsyncSession,
    bundle: ResolvedDatasetBundle,
    spec: SemanticQuerySpec,
    resolution: Resolution,
    bindings: list[DimensionBinding],
) -> ClarificationEvent | None:
    """Catch open-entity terms found only by the planner, including list predicates."""
    opened = {
        name.casefold(): d
        for d in bundle.dimensions
        if d.value_mode == "open_entity"
        for name in (d.code, d.column_expr.split(".")[-1])
    }
    for f in spec.filters:
        dim = opened.get(f.field.split(".")[-1].casefold())
        if (
            not dim
            or f in [c.predicate for c in resolution.choices]
            or f.op in {"is_null", "is_not_null"}
        ):
            continue
        values = f.value if isinstance(f.value, list) else [f.value]
        for i, raw in enumerate(values):
            term = str(raw).strip("%") if f.op == "like" else str(raw)
            hits, nearest = await candidates(session, dim, term)
            confirmed = next(
                (
                    b.canonical_value
                    for b in bindings
                    if b.dimension == dim.code
                    and normalize(b.term) == normalize(term)
                    and b.canonical_value in (hits or nearest)
                ),
                None,
            )
            if confirmed or len(hits) == 1:
                values[i] = confirmed or hits[0]
                if f.op in {"contains", "like"}:
                    f.op = "eq"
            elif (
                hits
                and dim.multi_match_policy == "contains"
                and f.op in {"eq", "like", "contains"}
                and all(normalize(term) in normalize(v) for v in hits)
            ):
                policy = _apply_contains_policy(dim, term, hits)
                if policy is None:
                    clean, _ = _classify_contains_noise(term, hits)
                    return entity_card(
                        dim, term, clean or hits, nearest, hide_candidates(bundle, dim)
                    )
                f.op, val, note = policy
                if isinstance(val, list):
                    values[i : i + 1] = val
                else:
                    values[i] = val
                if note:
                    resolution.notes.append(note)
                if isinstance(val, list):
                    f.value = values
                    break
            else:
                return entity_card(dim, term, hits, nearest, hide_candidates(bundle, dim))
        f.value = values if isinstance(f.value, list) else values[0]
    return None
