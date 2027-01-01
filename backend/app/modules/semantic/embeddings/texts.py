"""Canonical compliant metadata text builder and SHA-256 content hashing."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from app.db.models.semantic import (
    BusinessRule,
    Dataset,
    Dimension,
    Domain,
    GoldenSQL,
    Metric,
    TableCatalogEntry,
)
from app.modules.catalog_policy import (
    authorized_names,
    field_names,
    metric_key,
    physical_inventory,
    safe_text,
)

_INELIGIBLE_GOLDEN_STATUSES = frozenset({"draft", "pending_review", "deprecated", "rejected"})
_PII_ROLES = frozenset({"pii", "secret", "credential", "sensitive"})


@dataclass(frozen=True, slots=True)
class EmbeddingDocument:
    """Canonicalized, policy-checked metadata document ready for embedding."""

    entity_type: str
    entity_id: uuid.UUID
    domain_id: uuid.UUID | None
    dataset_id: uuid.UUID | None
    text: str
    content_hash: str
    no_egress: bool
    is_sensitive: bool
    skip_reason: str | None = None  # None = eligible to embed


def _compute_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _join_parts(parts: list[tuple[str, str]]) -> str:
    return "\n".join(f"{label}: {val.strip()}" for label, val in parts if val and val.strip())


def build_dataset_document(
    ds: Dataset,
    *,
    domain: Domain | None,
    restricted_cols: set[str] | None = None,
    inventory_complete: bool = True,
    source_no_egress: bool = False,
    for_external: bool = False,
) -> EmbeddingDocument:
    no_egress = bool(source_no_egress or ds.no_egress or (domain.no_egress if domain else False))
    restricted = {c.casefold() for c in (restricted_cols or set())}
    if not ds.is_active or (domain is not None and not domain.is_active):
        return EmbeddingDocument(
            "dataset", ds.id, ds.domain_id, ds.id, "", "", no_egress, False, "inactive"
        )
    if for_external and no_egress:
        return EmbeddingDocument(
            "dataset", ds.id, ds.domain_id, ds.id, "", "", True, False, "no_egress_policy"
        )

    restricted.update(field_names(ds) - authorized_names(ds, restricted))
    col_lines: list[str] = []
    for col in (ds.columns_json or [])[:80]:
        if not isinstance(col, dict):
            continue
        c_name = str(col.get("name") or "").strip()
        if not c_name:
            continue
        role = str(col.get("role") or "").strip().lower()
        if c_name.casefold() in restricted or role in _PII_ROLES:
            continue
        comment = str(col.get("comment") or col.get("description") or "").strip()
        c_type = str(col.get("type") or col.get("data_type") or "").strip()
        comment = safe_text(comment, restricted, inventory_complete)
        piece = c_name
        if c_type:
            piece += f"({c_type})"
        if comment:
            piece += f" {comment}"
        col_lines.append(piece)

    parts: list[tuple[str, str]] = [
        ("类型", "数据集"),
        ("名称", ds.name),
        ("编码", ds.code),
        ("描述", safe_text(ds.description, restricted, inventory_complete)),
        ("物理表", ds.source_table),
        ("默认时间字段", safe_text(ds.default_time_column or "", restricted)),
        ("字段", "；".join(col_lines)),
    ]
    text = _join_parts(parts)
    chash = _compute_hash(
        {
            "t": "dataset",
            "text": text,
            "no_egress": no_egress,
            "for_external": for_external,
        }
    )
    return EmbeddingDocument("dataset", ds.id, ds.domain_id, ds.id, text, chash, no_egress, False)


def build_metric_document(
    m: Metric,
    *,
    ds: Dataset | None,
    domain: Domain | None,
    restricted_cols: set[str] | None = None,
    inventory_complete: bool = True,
    source_no_egress: bool = False,
    for_external: bool = False,
    dialect: str | None = None,
) -> EmbeddingDocument:
    no_egress = bool(
        source_no_egress
        or m.no_egress
        or (ds.no_egress if ds else False)
        or (domain.no_egress if domain else False)
    )
    domain_id = ds.domain_id if ds else uuid.UUID(int=0)
    if (
        not m.is_active
        or ds is None
        or not ds.is_active
        or (domain is not None and not domain.is_active)
    ):
        return EmbeddingDocument(
            "metric", m.id, domain_id, m.dataset_id, "", "", no_egress, False, "inactive"
        )
    if m.compute_mode == "python" and m.status != "certified":
        return EmbeddingDocument(
            "metric",
            m.id,
            domain_id,
            m.dataset_id,
            "",
            "",
            no_egress,
            False,
            "uncertified_python_metric",
        )
    if for_external and no_egress:
        return EmbeddingDocument(
            "metric", m.id, domain_id, m.dataset_id, "", "", True, False, "no_egress_policy"
        )

    denied = {c.casefold() for c in (restricted_cols or set())}
    allowed = authorized_names(ds, denied)
    denied.update(field_names(ds) - allowed)
    canonical_expr = metric_key(m, allowed, denied=denied, dialect=dialect)
    if not canonical_expr:
        return EmbeddingDocument(
            "metric",
            m.id,
            domain_id,
            m.dataset_id,
            "",
            "",
            no_egress,
            True,
            "restricted_dependency",
        )
    m_meta = m.metadata_json or {}
    aliases = [str(a) for a in (m_meta.get("aliases") or []) if a]
    syns = [str(s) for s in (m.synonyms_json or []) if s]
    parts: list[tuple[str, str]] = [
        ("类型", "指标"),
        ("名称", m.name),
        ("编码", m.code),
        ("所属数据集", ds.name),
        ("同义词", "、".join([*syns, *aliases])),
        ("描述", m.description),
        ("业务口径", str(m_meta.get("biz_def") or "")),
        ("单位", m.unit or ""),
        ("聚合", m.agg_type),
        ("状态", m.status),
    ]
    # Never embed expression_sql for no_egress metrics; emit only the validated canonical form.
    if not no_egress and m.compute_mode == "sql" and canonical_expr:
        parts.append(("口径表达式", canonical_expr[:300]))
    text = _join_parts(
        [
            (
                label,
                safe_text(
                    value, denied, inventory_complete or label not in {"描述", "业务口径", "同义词"}
                ),
            )
            for label, value in parts
        ]
    )
    chash = _compute_hash(
        {
            "t": "metric",
            "text": text,
            "no_egress": no_egress,
            "status": m.status,
            "version": m.version,
            "for_external": for_external,
        }
    )
    return EmbeddingDocument("metric", m.id, domain_id, m.dataset_id, text, chash, no_egress, False)


def build_dimension_document(
    dim: Dimension,
    *,
    ds: Dataset | None,
    domain: Domain | None,
    restricted_cols: set[str] | None = None,
    source_no_egress: bool = False,
    for_external: bool = False,
) -> EmbeddingDocument:
    from app.modules.access.engine import extract_column_names

    restricted_cf = {c.casefold() for c in (restricted_cols or set())}
    referenced = extract_column_names(dim.column_expr)
    is_col_restricted = bool(
        restricted_cf and (referenced is None or referenced.intersection(restricted_cf))
    )
    is_sensitive = bool(dim.is_sensitive or is_col_restricted)
    no_egress = bool(
        source_no_egress
        or dim.no_egress
        or is_sensitive
        or (ds.no_egress if ds else False)
        or (domain.no_egress if domain else False)
    )
    domain_id = ds.domain_id if ds else uuid.UUID(int=0)
    if (
        not dim.is_active
        or ds is None
        or not ds.is_active
        or (domain is not None and not domain.is_active)
    ):
        return EmbeddingDocument(
            "dimension",
            dim.id,
            domain_id,
            dim.dataset_id,
            "",
            "",
            no_egress,
            is_sensitive,
            "inactive",
        )
    if for_external and (no_egress or is_sensitive):
        return EmbeddingDocument(
            "dimension",
            dim.id,
            domain_id,
            dim.dataset_id,
            "",
            "",
            no_egress,
            is_sensitive,
            "no_egress_or_sensitive",
        )

    parts: list[tuple[str, str]] = [
        ("类型", "维度"),
        ("名称", dim.name),
        ("编码", dim.code),
        ("所属数据集", ds.name),
        ("值模式", dim.value_mode),
        ("同义词", "、".join(str(s) for s in (dim.synonyms_json or []) if s and "=" not in str(s))),
        ("描述", dim.description),
    ]
    if dim.value_mode == "time" or dim.is_time_dimension:
        grains = "、".join(str(g) for g in (dim.allowed_granularities_json or []) if g)
        if dim.default_time_granularity:
            parts.append(("默认时间粒度", dim.default_time_granularity))
        if grains:
            parts.append(("支持时间粒度", grains))
    # Never embed open_entity dictionary entries, nor enum values for sensitive/no_egress dims
    elif (
        dim.value_mode == "enum"
        and not is_sensitive
        and not no_egress
        and 0 < len(dim.enum_values_json or []) <= 50
    ):
        parts.append(("枚举值", "、".join(str(v) for v in dim.enum_values_json[:50] if v)))

    text = _join_parts(parts)
    chash = _compute_hash(
        {
            "t": "dimension",
            "text": text,
            "no_egress": no_egress,
            "is_sensitive": is_sensitive,
            "value_mode": dim.value_mode,
            "for_external": for_external,
        }
    )
    return EmbeddingDocument(
        "dimension", dim.id, domain_id, dim.dataset_id, text, chash, no_egress, is_sensitive
    )


def build_rule_document(
    rule: BusinessRule,
    *,
    ds: Dataset | None,
    domain: Domain | None,
    source_no_egress: bool = False,
    for_external: bool = False,
) -> EmbeddingDocument:
    no_egress = bool(
        source_no_egress
        or (ds.no_egress if ds else False)
        or (domain.no_egress if domain else False)
    )
    if (
        not rule.is_active
        or (domain is not None and not domain.is_active)
        or (rule.dataset_id is not None and (ds is None or not ds.is_active))
    ):
        return EmbeddingDocument(
            "business_rule",
            rule.id,
            rule.domain_id,
            rule.dataset_id,
            "",
            "",
            no_egress,
            False,
            "inactive",
        )
    if for_external and no_egress:
        return EmbeddingDocument(
            "business_rule",
            rule.id,
            rule.domain_id,
            rule.dataset_id,
            "",
            "",
            True,
            False,
            "no_egress_policy",
        )

    parts: list[tuple[str, str]] = [
        ("类型", "业务规则"),
        ("标题", rule.title),
        ("编码", rule.code or ""),
        ("规则类型", rule.rule_type),
        ("触发词", "、".join(str(t) for t in (rule.triggers_json or []) if t)),
        ("规则内容", rule.rule_text[:600]),
    ]
    text = _join_parts(parts)
    chash = _compute_hash(
        {
            "t": "business_rule",
            "text": text,
            "no_egress": no_egress,
            "priority": rule.priority,
            "for_external": for_external,
        }
    )
    return EmbeddingDocument(
        "business_rule", rule.id, rule.domain_id, rule.dataset_id, text, chash, no_egress, False
    )


def build_golden_document(
    g: GoldenSQL,
    *,
    ds: Dataset | None,
    domain: Domain | None,
    source_no_egress: bool = False,
    for_external: bool = False,
) -> EmbeddingDocument:
    no_egress = bool(
        source_no_egress
        or (ds.no_egress if ds else False)
        or (domain.no_egress if domain else False)
    )
    domain_id = ds.domain_id if ds else uuid.UUID(int=0)
    status_low = str(g.status or "verified").casefold()
    if ds is None or not ds.is_active or (domain is not None and not domain.is_active):
        return EmbeddingDocument(
            "golden_sql", g.id, domain_id, g.dataset_id, "", "", no_egress, False, "inactive"
        )
    if not g.is_verified or status_low in _INELIGIBLE_GOLDEN_STATUSES:
        return EmbeddingDocument(
            "golden_sql",
            g.id,
            domain_id,
            g.dataset_id,
            "",
            "",
            no_egress,
            False,
            "unverified_or_ineligible",
        )
    if for_external and no_egress:
        return EmbeddingDocument(
            "golden_sql", g.id, domain_id, g.dataset_id, "", "", True, False, "no_egress_policy"
        )

    # Deliberately omit raw sql_text literals so filter values never leak into embeddings
    parts: list[tuple[str, str]] = [
        ("类型", "标准问答"),
        ("问题", g.question),
        ("相似问法", "、".join(str(v) for v in (g.variants_json or []) if v)),
        ("标签", "、".join(str(t) for t in (g.tags_json or []) if t)),
        ("关联指标", "、".join(str(m) for m in (g.metric_codes_json or []) if m)),
        ("所属数据集", ds.name),
    ]
    text = _join_parts(parts)
    chash = _compute_hash(
        {
            "t": "golden_sql",
            "text": text,
            "no_egress": no_egress,
            "status": g.status,
            "is_verified": g.is_verified,
            "for_external": for_external,
        }
    )
    return EmbeddingDocument(
        "golden_sql", g.id, domain_id, g.dataset_id, text, chash, no_egress, False
    )


def build_table_catalog_document(
    entry: TableCatalogEntry,
    *,
    domain: Domain | None,
    ds: Dataset | None = None,
    allowed_columns: set[str] | None = None,
    source_no_egress: bool = False,
    for_external: bool = False,
) -> EmbeddingDocument:
    """Build canonical text for a unified table catalog entry (modeled or unmodeled)."""
    no_egress = bool(
        source_no_egress
        or entry.no_egress
        or (ds.no_egress if ds is not None else False)
        or (domain.no_egress if domain is not None else False)
    )
    if (
        not entry.is_active
        or (domain is not None and not domain.is_active)
        or (entry.is_modeled and ds is not None and not ds.is_active)
    ):
        return EmbeddingDocument(
            "table_catalog",
            entry.id,
            entry.domain_id,
            entry.dataset_id,
            "",
            "",
            no_egress,
            False,
            "inactive",
        )
    if for_external and no_egress:
        return EmbeddingDocument(
            "table_catalog",
            entry.id,
            entry.domain_id,
            entry.dataset_id,
            "",
            "",
            True,
            False,
            "no_egress_policy",
        )

    names, complete = physical_inventory(entry)
    denied = (names | (field_names(ds) if ds else set())) - {
        n.casefold() for n in allowed_columns or set()
    }
    col_lines: list[str] = []
    if not no_egress:
        for col in (entry.column_comments_json or [])[:80]:
            if not isinstance(col, dict):
                continue
            c_name = str(col.get("name") or "").strip()
            if not c_name or not allowed_columns or c_name not in allowed_columns:
                continue
            c_type = str(col.get("type") or col.get("data_type") or "").strip()
            comment = str(col.get("comment") or col.get("description") or "").strip()
            comment = safe_text(comment, denied, complete)
            piece = c_name
            if c_type:
                piece += f"({c_type})"
            if comment:
                piece += f" {comment}"
            col_lines.append(piece)

    qualified = f"{entry.schema_name}.{entry.table_name}" if entry.schema_name else entry.table_name
    parts: list[tuple[str, str]] = [
        ("类型", "表目录"),
        ("建模状态", "已建模数据集" if entry.is_modeled else "未建模物理表"),
        ("名称", entry.display_name or entry.table_name),
        ("物理表", qualified),
        ("表注释", entry.table_comment),
        ("别名", "、".join(str(a) for a in (entry.aliases_json or []) if a)),
        ("业务描述", entry.business_description),
        ("典型问法", "；".join(str(q) for q in (entry.sample_questions_json or []) if q)),
        ("字段", "；".join(col_lines)),
    ]
    text = _join_parts(
        [
            (
                label,
                safe_text(
                    value,
                    denied,
                    complete or label not in {"表注释", "别名", "业务描述", "典型问法"},
                ),
            )
            for label, value in parts
        ]
    )
    chash = _compute_hash(
        {
            "t": "table_catalog",
            "text": text,
            "is_modeled": entry.is_modeled,
            "no_egress": no_egress,
            "for_external": for_external,
        }
    )
    return EmbeddingDocument(
        "table_catalog",
        entry.id,
        entry.domain_id,
        entry.dataset_id,
        text,
        chash,
        no_egress,
        False,
    )
