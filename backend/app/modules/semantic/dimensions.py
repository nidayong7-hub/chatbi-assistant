"""Dimension configuration and the shared local alias dictionary."""

import re
import unicodedata
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequestError
from app.db.models.semantic import Dimension, DimensionValueEntry
from app.modules.semantic.schemas import DimensionOptions, YamlDimensionItem


def normalize(term: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", term).casefold()).strip()


def options(
    payload: DimensionOptions, meta: dict[str, Any], values: list[str], time: bool
) -> dict[str, Any]:
    config = payload.model_dump(include=set(DimensionOptions.model_fields))
    if "value_mode" not in payload.model_fields_set:
        if time or meta.get("dim_type") == "time":
            config["value_mode"] = "time"
        elif (
            meta.get("high_cardinality")
            or meta.get("is_high_cardinality")
            or len(values) > 50
            or (not values and meta.get("pg_trgm_local"))
        ):
            config["value_mode"] = "open_entity"
    if isinstance(payload, YamlDimensionItem):
        config.update(
            payload.model_dump(
                include={"synced_value_count", "last_synced_at", "sync_status", "sync_error"}
            )
        )
    return config


def validate_options(config: dict[str, Any]) -> None:
    allowed = config["allowed_granularities_json"]
    default = config["default_time_granularity"]
    if allowed and default and default not in allowed:
        raise BadRequestError("默认粒度必须在允许粒度内", code="INVALID_TIME_GRAIN")


async def reset_index(session: AsyncSession, dim: Dimension) -> None:
    await session.execute(
        delete(DimensionValueEntry).where(DimensionValueEntry.dimension_id == dim.id)
    )
    dim.sync_status = "idle"
    dim.synced_value_count = 0
    dim.last_synced_at = None
    dim.sync_error = None


def enum_terms(dim: Dimension) -> dict[str, str]:
    values = {v: v for v in dim.enum_values_json or [] if v.strip()}
    for item in (dim.metadata_json or {}).get("enum_items") or []:
        if not isinstance(item, dict):
            continue
        label, code = str(item.get("label", "")), str(item.get("code", ""))
        canonical = code if code in values else label if label in values else code or label
        aliases = item.get("aliases") or item.get("alias") or ""
        if isinstance(aliases, str):
            aliases = re.split(r"[/,，、|]", aliases)
        if not isinstance(aliases, list):
            aliases = []
        for term in [label, code, *aliases]:
            if isinstance(term, str) and term.strip() and canonical:
                values.setdefault(term.strip(), canonical)
    for item in dim.synonyms_json or []:
        label, sep, code = item.partition("=")
        if sep and label.strip() and code.strip() in values:
            values[label.strip()] = values[code.strip()]
    return values


def preferred(dims: list[Dimension]) -> Dimension | None:
    if any(d.ambiguity_policy != "default_priority" for d in dims):
        return None
    ordered = sorted(dims, key=lambda d: d.disambiguation_priority, reverse=True)
    return (
        ordered[0]
        if ordered[0].disambiguation_priority > ordered[1].disambiguation_priority
        else None
    )


def conflicts(dims: list[Dimension]) -> list[dict[str, Any]]:
    words: dict[tuple[Any, str], list[Dimension]] = {}
    for dim in dims:
        if dim.is_active and dim.value_mode == "enum":
            for word in sorted({normalize(w) for w in enum_terms(dim)}):
                words.setdefault((dim.dataset_id, word), []).append(dim)
    result = []
    for (_, word), matches in words.items():
        if len(matches) < 2:
            continue
        winner = preferred(matches)
        result.append(
            {
                "term": word,
                "strategy": "default_priority" if winner else "force_clarify",
                "default_dimension": winner.code if winner else None,
                "dimensions": [
                    {
                        "id": str(d.id),
                        "dataset_id": str(d.dataset_id),
                        "code": d.code,
                        "name": d.name,
                        "ambiguity_policy": d.ambiguity_policy,
                        "disambiguation_priority": d.disambiguation_priority,
                    }
                    for d in matches
                ],
            }
        )
    return result
