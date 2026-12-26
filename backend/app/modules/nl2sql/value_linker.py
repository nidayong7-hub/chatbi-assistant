"""Local dictionary matching only. No connector, row sampling or model access."""

from __future__ import annotations

import re
from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequestError
from app.db.models.semantic import Dimension
from app.modules.nl2sql.contracts import SemanticQuerySpec
from app.modules.semantic.retrieval import trigram_similarity


def _normalize(value: str) -> str:
    return re.sub(r"[\s_-]+", "", value.casefold()).removesuffix("地区").removesuffix("区")


def _aliases(dim: Dimension) -> dict[str, str]:
    # Plain synonyms name the field, not its values. Only explicit alias=value
    # pairs may map an unrelated label to a storage code.
    aliases = {}
    for item in dim.synonyms_json or []:
        label, sep, code = item.partition("=")
        if sep and label.strip() and code.strip() in (dim.enum_values_json or []):
            aliases[label.strip()] = code.strip()
    return aliases


def local_literals(dimensions: list[Dimension], question: str) -> dict[str, str]:
    """Keep literal matches from restricted dictionaries local, including during rewrite."""
    private = {
        v
        for d in dimensions
        if d.is_sensitive or d.no_egress or len(d.enum_values_json or []) > 50
        for v in [*(d.enum_values_json or []), *_aliases(d)]
        if v and v in question
    }
    # Prevent overlapping values from producing unused or partially replaced tokens.
    literals: dict[str, str] = {}
    for value in sorted(private, key=lambda s: (-len(s), s)):
        if value in question:
            literals[f"__LOCAL_{len(literals)}__"] = value
            question = question.replace(value, "\0")
    return literals


def mask_literals(value: str, literals: dict[str, str]) -> str:
    if not literals:
        return value
    tokens = {raw: token for token, raw in literals.items()}
    return re.sub("|".join(map(re.escape, tokens)), lambda match: tokens[match[0]], value)


async def _best_value(session: AsyncSession, dim: Dimension, value: str) -> str:
    choices = list(dict.fromkeys(dim.enum_values_json or []))
    if not choices or value in choices:
        return value
    aliases = _aliases(dim)
    if value in aliases:
        return aliases[value]
    normalized = _normalize(value)
    if not normalized:
        return value
    exact = [v for v in choices if _normalize(v) == normalized]
    if exact:
        return exact[0] if len(exact) == 1 else value
    scores: list[tuple[float, str]] = []
    if session.get_bind().dialect.name == "postgresql":
        try:
            async with session.begin_nested():
                rows = await session.execute(
                    text(
                        "SELECT similarity(:value, candidate) AS score, candidate "
                        "FROM unnest(CAST(:choices AS text[])) AS t(candidate) "
                        "ORDER BY score DESC, candidate LIMIT 2"
                    ),
                    {"value": value, "choices": choices},
                )
                scores = [(cast(float, score), str(candidate)) for score, candidate in rows]
        except SQLAlchemyError:
            # The savepoint keeps the outer trace transaction usable without pg_trgm.
            pass
    if not scores:
        scores = sorted(
            ((trigram_similarity(normalized, _normalize(v)), v) for v in choices), reverse=True
        )[:2]
    if scores and scores[0][0] >= 0.6 and (len(scores) == 1 or scores[0][0] - scores[1][0] >= 0.1):
        return scores[0][1]
    return value


async def link_filter_values(
    session: AsyncSession,
    spec: SemanticQuerySpec,
    dimensions: list[Dimension],
    literals: dict[str, str],
) -> tuple[SemanticQuerySpec, int, bool]:
    """Return a new spec, aggregate change count and whether SQL must stay private."""
    lookup = {
        name.casefold(): d
        for d in dimensions
        if d.is_active
        for name in (d.code, d.column_expr.split(".")[-1], *(d.synonyms_json or []))
    }
    linked = spec.model_copy(deep=True)
    changed = 0
    private = False
    consumed: set[str] = set()
    for predicate in linked.filters:
        dim = lookup.get(predicate.field.split(".")[-1].casefold())
        if not dim:
            continue
        private |= bool(dim.no_egress or dim.is_sensitive or len(dim.enum_values_json or []) > 50)
        sequence = isinstance(predicate.value, list)
        values: list[Any] = predicate.value if sequence else [predicate.value]
        for i, raw in enumerate(values):
            if not isinstance(raw, str):
                continue
            value = raw
            for token, literal in literals.items():
                if token in raw and literal in [*(dim.enum_values_json or []), *_aliases(dim)]:
                    value = value.replace(token, literal)
                    consumed.add(token)
            if predicate.op in {"eq", "neq", "in", "not_in"}:
                value = await _best_value(session, dim, value)
            changed += int(value != raw)
            values[i] = value
        predicate.value = values if sequence else values[0]
    if consumed != literals.keys():
        raise BadRequestError("无法确认受保护值的筛选条件。", code="LOCAL_VALUES_REQUIRED")
    return linked, changed, private
