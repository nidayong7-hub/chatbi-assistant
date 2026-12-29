"""Declarative YAML import/export with Pydantic validation and idempotent upsert."""

from __future__ import annotations

import uuid
from typing import Any

import yaml
from pydantic import ValidationError

from app.core.errors import BadRequestError, ConflictError, NotFoundError, ValidationDomainError
from app.db.models.semantic import (
    BusinessRule,
    Dataset,
    Dimension,
    Domain,
    GoldenSQL,
    Metric,
)
from app.db.models.tenant import DEFAULT_TENANT_ID
from app.modules.python_metrics.config import PythonConfig
from app.modules.python_metrics.governance import check_columns, revoke_trial, snapshot
from app.modules.semantic.dimensions import options, reset_index, validate_options
from app.modules.semantic.embeddings import (
    invalidate_dataset_embeddings,
    invalidate_domain_embeddings,
    invalidate_entity_embeddings,
    mark_entity_stale,
)
from app.modules.semantic.repository import SemanticRepository
from app.modules.semantic.schemas import (
    DimensionMetadata,
    SemanticYamlBundle,
    YamlBusinessRuleItem,
    YamlDatasetItem,
    YamlDimensionItem,
    YamlDomainBlock,
    YamlGoldenSqlItem,
    YamlImportSummary,
    YamlMetricItem,
)

MAX_YAML_BYTES = 2_000_000


def parse_yaml_bundle(yaml_content: str) -> SemanticYamlBundle:
    """Safely parse and strictly validate a declarative semantic YAML document."""
    if not yaml_content or not yaml_content.strip():
        raise BadRequestError("YAML content must not be empty", code="YAML_EMPTY")
    if len(yaml_content.encode("utf-8")) > MAX_YAML_BYTES:
        raise BadRequestError(
            f"YAML content exceeds maximum allowed size ({MAX_YAML_BYTES} bytes)",
            code="YAML_TOO_LARGE",
        )
    try:
        raw = yaml.safe_load(yaml_content)
    except yaml.YAMLError as exc:
        raise BadRequestError(
            f"Malformed YAML syntax: {exc}",
            code="YAML_SYNTAX_ERROR",
        ) from exc
    if not isinstance(raw, dict):
        raise ValidationDomainError(
            "Semantic YAML root document must be a mapping object",
            code="YAML_SCHEMA_INVALID",
        )
    try:
        bundle = SemanticYamlBundle.model_validate(raw)
    except ValidationError as exc:
        errs = exc.errors()
        if errs:
            loc = ".".join(str(p) for p in errs[0]["loc"])
            msg = str(errs[0]["msg"])
        else:
            loc = ""
            msg = "Invalid YAML schema"
        raise ValidationDomainError(
            f"{loc}: {msg}" if loc else msg,
            code="YAML_SCHEMA_INVALID",
        ) from exc

    # Cross-reference validation (unique dataset codes, valid rule dataset_code refs)
    seen_ds: set[str] = set()
    for ds in bundle.datasets:
        if ds.code in seen_ds:
            raise ValidationDomainError(
                f"Duplicate dataset code '{ds.code}' in YAML bundle",
                code="YAML_DUPLICATE_CODE",
            )
        seen_ds.add(ds.code)

        seen_m: set[str] = set()
        for m in ds.metrics:
            if m.code in seen_m:
                raise ValidationDomainError(
                    f"Duplicate metric code '{m.code}' in dataset '{ds.code}'",
                    code="YAML_DUPLICATE_CODE",
                )
            seen_m.add(m.code)
            if m.python_config:
                check_columns(m.code, m.python_config, ds.columns)
                m.status = "draft"

        seen_d: set[str] = set()
        for dim in ds.dimensions:
            if dim.code in seen_d:
                raise ValidationDomainError(
                    f"Duplicate dimension code '{dim.code}' in dataset '{ds.code}'",
                    code="YAML_DUPLICATE_CODE",
                )
            seen_d.add(dim.code)

        seen_g: set[str] = set()
        for g in ds.golden_sqls:
            if g.code:
                if g.code in seen_g:
                    raise ValidationDomainError(
                        f"Duplicate golden_sql code '{g.code}' in dataset '{ds.code}'",
                        code="YAML_DUPLICATE_CODE",
                    )
                seen_g.add(g.code)

    seen_r: set[str] = set()
    for r in bundle.business_rules:
        if r.code:
            if r.code in seen_r:
                raise ValidationDomainError(
                    f"Duplicate business_rule code '{r.code}' in domain '{bundle.domain.code}'",
                    code="YAML_DUPLICATE_CODE",
                )
            seen_r.add(r.code)
        if r.dataset_code and r.dataset_code not in seen_ds:
            raise ValidationDomainError(
                f"BusinessRule '{r.title}' references unknown dataset_code '{r.dataset_code}'",
                code="YAML_INVALID_REF",
            )

    return bundle


def _bump(counts: dict[str, int], key: str) -> None:
    counts[key] = counts.get(key, 0) + 1


def _set_if_changed(obj: object, field: str, value: object) -> bool:
    if getattr(obj, field) != value:
        setattr(obj, field, value)
        return True
    return False


async def _resolve_datasource_id(
    repo: SemanticRepository,
    ds_item: YamlDatasetItem,
    default_datasource_id: uuid.UUID | None,
    *,
    tenant_id: uuid.UUID,
) -> uuid.UUID:
    if ds_item.datasource_id is not None:
        ds = await repo.get_datasource_by_id(ds_item.datasource_id, tenant_id=tenant_id)
        if ds is None:
            raise NotFoundError(
                f"Datasource '{ds_item.datasource_id}' not found for dataset '{ds_item.code}'",
                code="DATASOURCE_NOT_FOUND",
            )
        return ds.id
    if ds_item.datasource_name:
        ds = await repo.get_datasource_by_name(ds_item.datasource_name, tenant_id=tenant_id)
        if ds is None:
            raise NotFoundError(
                f"Datasource named '{ds_item.datasource_name}' not found "
                f"for dataset '{ds_item.code}'",
                code="DATASOURCE_NOT_FOUND",
            )
        return ds.id
    if default_datasource_id is not None:
        ds = await repo.get_datasource_by_id(default_datasource_id, tenant_id=tenant_id)
        if ds is None:
            raise NotFoundError(
                f"Default datasource '{default_datasource_id}' not found",
                code="DATASOURCE_NOT_FOUND",
            )
        return ds.id
    raise ValidationDomainError(
        f"Dataset '{ds_item.code}' must specify datasource_id, datasource_name, "
        "or request default_datasource_id",
        code="YAML_MISSING_DATASOURCE",
    )


async def import_yaml_bundle(
    repo: SemanticRepository,
    yaml_content: str,
    *,
    tenant_id: uuid.UUID = DEFAULT_TENANT_ID,
    owner_id: uuid.UUID | None = None,
    default_datasource_id: uuid.UUID | None = None,
    dry_run: bool = False,
    actor_ctx: Any = None,
) -> YamlImportSummary:
    """Validate and idempotently upsert a semantic YAML bundle."""
    bundle = parse_yaml_bundle(yaml_content)
    created: dict[str, int] = {}
    updated: dict[str, int] = {}
    unchanged: dict[str, int] = {}

    # Pre-validate datasource references before mutating anything
    resolved_ds_ids: dict[str, uuid.UUID] = {}
    for ds_item in bundle.datasets:
        resolved_ds_ids[ds_item.code] = await _resolve_datasource_id(
            repo, ds_item, default_datasource_id, tenant_id=tenant_id
        )

    # 1. Upsert Domain
    domain = await repo.get_domain_by_code(bundle.domain.code, tenant_id=tenant_id)
    domain_id: uuid.UUID | None = None
    if domain is None:
        _bump(created, "domain")
        if not dry_run:
            domain = Domain(
                tenant_id=tenant_id,
                code=bundle.domain.code,
                name=bundle.domain.name,
                description=bundle.domain.description,
                egress_dlp_level=bundle.domain.egress_dlp_level,
                no_egress=bundle.domain.no_egress,
                is_active=bundle.domain.is_active,
                owner_id=owner_id,
            )
            repo.add(domain)
            await repo.flush()
            domain_id = domain.id
    else:
        domain_id = domain.id
        changed = False
        changed |= _set_if_changed(domain, "name", bundle.domain.name)
        changed |= _set_if_changed(domain, "description", bundle.domain.description)
        changed |= _set_if_changed(domain, "egress_dlp_level", bundle.domain.egress_dlp_level)
        changed |= _set_if_changed(domain, "no_egress", bundle.domain.no_egress)
        changed |= _set_if_changed(domain, "is_active", bundle.domain.is_active)
        if changed and not dry_run and (not domain.is_active or domain.no_egress):
            await invalidate_domain_embeddings(
                repo.session, domain_id=domain.id, tenant_id=tenant_id
            )
        _bump(updated if changed else unchanged, "domain")

    # 2. Upsert Datasets + nested Metrics / Dimensions / GoldenSQLs
    dataset_ids_by_code: dict[str, uuid.UUID] = {}
    for ds_item in bundle.datasets:
        dataset_rebound = False
        datasource_id = resolved_ds_ids[ds_item.code]
        dataset = (
            await repo.get_dataset_by_domain_code(domain.id, ds_item.code)
            if domain is not None
            else None
        )
        if dataset is None:
            _bump(created, "datasets")
            if not dry_run:
                assert domain is not None
                dataset = Dataset(
                    tenant_id=tenant_id,
                    domain_id=domain.id,
                    datasource_id=datasource_id,
                    code=ds_item.code,
                    name=ds_item.name,
                    description=ds_item.description,
                    source_schema=ds_item.source_schema,
                    source_table=ds_item.source_table,
                    base_sql=ds_item.base_sql,
                    default_time_column=ds_item.default_time_column,
                    allow_track2_sql=ds_item.allow_track2_sql,
                    egress_dlp_level=ds_item.egress_dlp_level,
                    no_egress=ds_item.no_egress,
                    columns_json=ds_item.columns,
                    is_active=ds_item.is_active,
                )
                repo.add(dataset)
                await repo.flush()
                init_cols = [
                    str(c["name"])
                    for c in (dataset.columns_json or [])
                    if isinstance(c, dict) and c.get("name")
                ]
                if init_cols:
                    from app.modules.access.engine import register_dataset_classified_columns

                    await register_dataset_classified_columns(
                        repo.session,
                        tenant_id=tenant_id,
                        dataset_id=dataset.id,
                        column_names=init_cols,
                    )
                dataset_ids_by_code[ds_item.code] = dataset.id
        else:
            if (
                dataset.is_active is False
                and ds_item.is_active is True
                and not (ds_item.source_schema and ds_item.source_schema.strip())
            ):
                raise ConflictError(
                    f"Dataset '{ds_item.code}' cannot be reactivated via YAML without an explicit "
                    "source_schema. Specify source_schema before setting is_active=true.",
                    code="DATASET_SCHEMA_REQUIRED_TO_ACTIVATE",
                )
            dataset_ids_by_code[ds_item.code] = dataset.id
            changed = False
            dataset_rebound = (
                dataset.datasource_id,
                dataset.source_schema,
                dataset.source_table,
                dataset.base_sql,
            ) != (
                datasource_id,
                ds_item.source_schema,
                ds_item.source_table,
                ds_item.base_sql,
            )
            if dataset_rebound:
                if actor_ctx is not None:
                    from app.modules.semantic.authz import assert_admin

                    assert_admin(actor_ctx, "change a dataset's physical binding via YAML")
                if not dry_run:
                    for bound in await repo.list_dimensions(
                        tenant_id=tenant_id, dataset_id=dataset.id
                    ):
                        if bound.value_mode == "open_entity":
                            await reset_index(repo.session, bound)
                    from app.modules.access.engine import invalidate_dataset_policies

                    actor_name = getattr(actor_ctx, "username", None) or "yaml_import"
                    await invalidate_dataset_policies(
                        repo.session,
                        tenant_id=tenant_id,
                        dataset_id=dataset.id,
                        actor=str(actor_name),
                        reason="YAML物理绑定变更·重置授权",
                    )
            changed |= _set_if_changed(dataset, "datasource_id", datasource_id)
            changed |= _set_if_changed(dataset, "name", ds_item.name)
            changed |= _set_if_changed(dataset, "description", ds_item.description)
            changed |= _set_if_changed(dataset, "source_schema", ds_item.source_schema)
            changed |= _set_if_changed(dataset, "source_table", ds_item.source_table)
            changed |= _set_if_changed(dataset, "base_sql", ds_item.base_sql)
            changed |= _set_if_changed(dataset, "default_time_column", ds_item.default_time_column)
            changed |= _set_if_changed(dataset, "allow_track2_sql", ds_item.allow_track2_sql)
            changed |= _set_if_changed(dataset, "egress_dlp_level", ds_item.egress_dlp_level)
            changed |= _set_if_changed(dataset, "no_egress", ds_item.no_egress)
            changed |= _set_if_changed(dataset, "columns_json", ds_item.columns)
            changed |= _set_if_changed(dataset, "is_active", ds_item.is_active)
            if changed and not dry_run:
                if not dataset.is_active or dataset.no_egress:
                    await invalidate_dataset_embeddings(
                        repo.session, dataset_id=dataset.id, tenant_id=tenant_id
                    )
                else:
                    await mark_entity_stale(
                        repo.session,
                        entity_type="dataset",
                        entity_id=dataset.id,
                        tenant_id=tenant_id,
                    )
            _bump(updated if changed else unchanged, "datasets")

        for m_item in ds_item.metrics:
            config = m_item.python_config.model_dump() if m_item.python_config else None
            if config and dataset is not None and not dry_run:
                await revoke_trial(repo.session, dataset, m_item.code)
            metric = (
                await repo.get_metric_by_dataset_code(dataset.id, m_item.code)
                if dataset is not None
                else None
            )
            if metric is None:
                _bump(created, "metrics")
                if not dry_run:
                    assert dataset is not None
                    metric = Metric(
                        tenant_id=tenant_id,
                        dataset_id=dataset.id,
                        code=m_item.code,
                        name=m_item.name,
                        description=m_item.description,
                        expression_sql=m_item.expression_sql,
                        compute_mode=m_item.compute_mode,
                        python_config=config,
                        agg_type=m_item.agg_type,
                        unit=m_item.unit,
                        status=m_item.status,
                        version=m_item.version,
                        no_egress=m_item.no_egress,
                        synonyms_json=m_item.synonyms,
                        metadata_json=m_item.metadata,
                        is_active=m_item.is_active,
                    )
                    repo.add(metric)
            else:
                changed = False
                if metric.compute_mode == "python" or config:
                    changed = metric.status != "draft"
                    snapshot(metric)
                    m_item.status = "draft"
                changed |= _set_if_changed(metric, "compute_mode", m_item.compute_mode)
                changed |= _set_if_changed(metric, "python_config", config)
                changed |= _set_if_changed(metric, "name", m_item.name)
                changed |= _set_if_changed(metric, "description", m_item.description)
                changed |= _set_if_changed(metric, "expression_sql", m_item.expression_sql)
                changed |= _set_if_changed(metric, "agg_type", m_item.agg_type)
                changed |= _set_if_changed(metric, "unit", m_item.unit)
                changed |= _set_if_changed(metric, "status", m_item.status)
                changed |= _set_if_changed(metric, "version", m_item.version)
                changed |= _set_if_changed(metric, "no_egress", m_item.no_egress)
                changed |= _set_if_changed(metric, "synonyms_json", m_item.synonyms)
                changed |= _set_if_changed(metric, "metadata_json", m_item.metadata)
                changed |= _set_if_changed(metric, "is_active", m_item.is_active)
                if changed and not dry_run:
                    if (
                        not metric.is_active
                        or metric.no_egress
                        or (metric.compute_mode == "python" and metric.status != "certified")
                    ):
                        await invalidate_entity_embeddings(
                            repo.session,
                            entity_type="metric",
                            entity_id=metric.id,
                            tenant_id=tenant_id,
                        )
                    else:
                        await mark_entity_stale(
                            repo.session,
                            entity_type="metric",
                            entity_id=metric.id,
                            tenant_id=tenant_id,
                        )
                _bump(updated if changed else unchanged, "metrics")

        for dim_item in ds_item.dimensions:
            config = options(
                dim_item, dim_item.metadata, dim_item.enum_values, dim_item.is_time_dimension
            )
            validate_options(config)
            dim_item.is_time_dimension = config["value_mode"] == "time"
            if config["value_mode"] != "enum":
                dim_item.enum_values = []
                dim_item.metadata.pop("enum_items", None)
            dim = (
                await repo.get_dimension_by_dataset_code(dataset.id, dim_item.code)
                if dataset is not None
                else None
            )
            if dim is None:
                _bump(created, "dimensions")
                if not dry_run:
                    assert dataset is not None
                    dim = Dimension(
                        **config,
                        tenant_id=tenant_id,
                        dataset_id=dataset.id,
                        code=dim_item.code,
                        name=dim_item.name,
                        description=dim_item.description,
                        column_expr=dim_item.column_expr,
                        data_type=dim_item.data_type,
                        is_time_dimension=dim_item.is_time_dimension,
                        is_sensitive=dim_item.is_sensitive,
                        no_egress=dim_item.no_egress,
                        enum_values_json=dim_item.enum_values,
                        synonyms_json=dim_item.synonyms,
                        metadata_json=dim_item.metadata,
                        is_active=dim_item.is_active,
                    )
                    repo.add(dim)
            else:
                changed = False
                reset = (
                    dataset_rebound
                    or dim.column_expr != dim_item.column_expr
                    or any(
                        (k == "value_mode" or k in dim_item.model_fields_set)
                        and config[k] != getattr(dim, k)
                        for k in (
                            "value_mode",
                            "sync_source_table",
                            "sync_source_column",
                            "sync_max_values",
                        )
                    )
                )
                for key, value in config.items():
                    if key in DimensionMetadata.model_fields and (
                        key in dim_item.model_fields_set or key == "value_mode"
                    ):
                        changed |= _set_if_changed(dim, key, value)
                if reset and not dry_run:
                    await reset_index(repo.session, dim)
                changed |= _set_if_changed(dim, "name", dim_item.name)
                changed |= _set_if_changed(dim, "description", dim_item.description)
                changed |= _set_if_changed(dim, "column_expr", dim_item.column_expr)
                changed |= _set_if_changed(dim, "data_type", dim_item.data_type)
                changed |= _set_if_changed(dim, "is_time_dimension", dim_item.is_time_dimension)
                changed |= _set_if_changed(dim, "is_sensitive", dim_item.is_sensitive)
                changed |= _set_if_changed(dim, "no_egress", dim_item.no_egress)
                changed |= _set_if_changed(dim, "enum_values_json", dim_item.enum_values)
                changed |= _set_if_changed(dim, "synonyms_json", dim_item.synonyms)
                changed |= _set_if_changed(dim, "metadata_json", dim_item.metadata)
                changed |= _set_if_changed(dim, "is_active", dim_item.is_active)
                if changed and not dry_run:
                    if not dim.is_active or dim.no_egress or dim.is_sensitive:
                        await invalidate_entity_embeddings(
                            repo.session,
                            entity_type="dimension",
                            entity_id=dim.id,
                            tenant_id=tenant_id,
                        )
                    else:
                        await mark_entity_stale(
                            repo.session,
                            entity_type="dimension",
                            entity_id=dim.id,
                            tenant_id=tenant_id,
                        )
                _bump(updated if changed else unchanged, "dimensions")

        for g_item in ds_item.golden_sqls:
            gs: GoldenSQL | None = None
            if dataset is not None:
                if g_item.code:
                    gs = await repo.get_golden_sql_by_dataset_code(dataset.id, g_item.code)
                if gs is None:
                    gs = await repo.get_golden_sql_by_question(
                        dataset.id, g_item.question, g_item.dialect
                    )
            if gs is None:
                _bump(created, "golden_sqls")
                if not dry_run:
                    assert dataset is not None
                    gs = GoldenSQL(
                        tenant_id=tenant_id,
                        dataset_id=dataset.id,
                        code=g_item.code,
                        question=g_item.question,
                        dialect=g_item.dialect,
                        sql_text=g_item.sql_text,
                        spec_json=g_item.spec,
                        tags_json=g_item.tags,
                        variants_json=g_item.variants,
                        metric_codes_json=g_item.metric_codes,
                        source=g_item.source,
                        status=g_item.status,
                        is_verified=g_item.is_verified,
                        created_by=owner_id,
                    )
                    repo.add(gs)
            else:
                changed = False
                changed |= _set_if_changed(gs, "code", g_item.code)
                changed |= _set_if_changed(gs, "question", g_item.question)
                changed |= _set_if_changed(gs, "dialect", g_item.dialect)
                changed |= _set_if_changed(gs, "sql_text", g_item.sql_text)
                changed |= _set_if_changed(gs, "spec_json", g_item.spec)
                changed |= _set_if_changed(gs, "tags_json", g_item.tags)
                changed |= _set_if_changed(gs, "variants_json", g_item.variants)
                changed |= _set_if_changed(gs, "metric_codes_json", g_item.metric_codes)
                changed |= _set_if_changed(gs, "source", g_item.source)
                changed |= _set_if_changed(gs, "status", g_item.status)
                changed |= _set_if_changed(gs, "is_verified", g_item.is_verified)
                if changed and not dry_run:
                    if not gs.is_verified or str(gs.status).casefold() in {
                        "draft",
                        "pending_review",
                        "deprecated",
                        "rejected",
                    }:
                        await invalidate_entity_embeddings(
                            repo.session,
                            entity_type="golden_sql",
                            entity_id=gs.id,
                            tenant_id=tenant_id,
                        )
                    else:
                        await mark_entity_stale(
                            repo.session,
                            entity_type="golden_sql",
                            entity_id=gs.id,
                            tenant_id=tenant_id,
                        )
                _bump(updated if changed else unchanged, "golden_sqls")

    # 3. Upsert BusinessRules
    for r_item in bundle.business_rules:
        target_dataset_id = (
            dataset_ids_by_code.get(r_item.dataset_code) if r_item.dataset_code else None
        )
        rule: BusinessRule | None = None
        if domain is not None:
            if r_item.code:
                rule = await repo.get_rule_by_domain_code(domain.id, r_item.code)
            if rule is None:
                rule = await repo.get_rule_by_natural_key(
                    domain.id, target_dataset_id, r_item.title
                )
        if rule is None:
            _bump(created, "business_rules")
            if not dry_run:
                assert domain is not None
                rule = BusinessRule(
                    tenant_id=tenant_id,
                    domain_id=domain.id,
                    dataset_id=target_dataset_id,
                    code=r_item.code,
                    title=r_item.title,
                    rule_text=r_item.rule_text,
                    rule_type=r_item.rule_type,
                    sql_expr=r_item.sql_expr,
                    triggers_json=r_item.triggers,
                    metadata_json=r_item.metadata,
                    priority=r_item.priority,
                    is_active=r_item.is_active,
                )
                repo.add(rule)
        else:
            changed = False
            changed |= _set_if_changed(rule, "dataset_id", target_dataset_id)
            changed |= _set_if_changed(rule, "code", r_item.code)
            changed |= _set_if_changed(rule, "title", r_item.title)
            changed |= _set_if_changed(rule, "rule_text", r_item.rule_text)
            changed |= _set_if_changed(rule, "rule_type", r_item.rule_type)
            changed |= _set_if_changed(rule, "sql_expr", r_item.sql_expr)
            changed |= _set_if_changed(rule, "triggers_json", r_item.triggers)
            changed |= _set_if_changed(rule, "metadata_json", r_item.metadata)
            changed |= _set_if_changed(rule, "priority", r_item.priority)
            changed |= _set_if_changed(rule, "is_active", r_item.is_active)
            if changed and not dry_run:
                if not rule.is_active:
                    await invalidate_entity_embeddings(
                        repo.session,
                        entity_type="business_rule",
                        entity_id=rule.id,
                        tenant_id=tenant_id,
                    )
                else:
                    await mark_entity_stale(
                        repo.session,
                        entity_type="business_rule",
                        entity_id=rule.id,
                        tenant_id=tenant_id,
                    )
            _bump(updated if changed else unchanged, "business_rules")

    if not dry_run:
        await repo.commit()
    else:
        await repo.session.rollback()

    return YamlImportSummary(
        domain_code=bundle.domain.code,
        domain_id=domain_id,
        dry_run=dry_run,
        created=created,
        updated=updated,
        unchanged=unchanged,
    )


async def export_domain_yaml(
    repo: SemanticRepository,
    domain: Domain,
) -> tuple[str, dict[str, int]]:
    """Serialize a domain and all its semantic assets into declarative YAML."""
    datasets = await repo.list_datasets(domain_id=domain.id)
    ds_code_by_id = {d.id: d.code for d in datasets}
    ds_items: list[YamlDatasetItem] = []

    metric_total = 0
    dim_total = 0
    golden_total = 0

    for ds in datasets:
        source_ds = await repo.get_datasource_by_id(ds.datasource_id)
        metrics = await repo.list_metrics(dataset_id=ds.id)
        dims = await repo.list_dimensions(dataset_id=ds.id)
        goldens = await repo.list_golden_sqls(dataset_id=ds.id)
        metric_total += len(metrics)
        dim_total += len(dims)
        golden_total += len(goldens)

        ds_items.append(
            YamlDatasetItem(
                code=ds.code,
                name=ds.name,
                description=ds.description,
                datasource_name=source_ds.name if source_ds else None,
                datasource_id=ds.datasource_id,
                source_schema=ds.source_schema,
                source_table=ds.source_table,
                base_sql=ds.base_sql,
                default_time_column=ds.default_time_column,
                allow_track2_sql=ds.allow_track2_sql,
                egress_dlp_level=ds.egress_dlp_level,
                no_egress=ds.no_egress,
                columns=list(ds.columns_json or []),
                is_active=ds.is_active,
                metrics=[
                    YamlMetricItem(
                        code=m.code,
                        name=m.name,
                        description=m.description,
                        expression_sql=m.expression_sql,
                        compute_mode=m.compute_mode,
                        python_config=PythonConfig.model_validate(m.python_config)
                        if m.python_config
                        else None,
                        agg_type=m.agg_type,
                        unit=m.unit,
                        status=m.status,
                        version=m.version,
                        no_egress=m.no_egress,
                        synonyms=list(m.synonyms_json or []),
                        metadata=dict(m.metadata_json or {}),
                        is_active=m.is_active,
                    )
                    for m in metrics
                ],
                dimensions=[
                    YamlDimensionItem(
                        **DimensionMetadata.model_validate(dim, from_attributes=True).model_dump(),
                        code=dim.code,
                        name=dim.name,
                        description=dim.description,
                        column_expr=dim.column_expr,
                        data_type=dim.data_type,
                        is_time_dimension=dim.is_time_dimension,
                        is_sensitive=dim.is_sensitive,
                        no_egress=dim.no_egress,
                        enum_values=list(dim.enum_values_json or [])
                        if dim.value_mode == "enum"
                        else [],
                        synonyms=list(dim.synonyms_json or []),
                        metadata={
                            k: v
                            for k, v in dim.metadata_json.items()
                            if dim.value_mode == "enum" or k != "enum_items"
                        },
                        is_active=dim.is_active,
                    )
                    for dim in dims
                ],
                golden_sqls=[
                    YamlGoldenSqlItem(
                        code=g.code,
                        question=g.question,
                        dialect=g.dialect,
                        sql_text=g.sql_text,
                        spec=g.spec_json,
                        tags=list(g.tags_json or []),
                        variants=list(g.variants_json or []),
                        metric_codes=list(g.metric_codes_json or []),
                        source=g.source,
                        status=g.status,
                        is_verified=g.is_verified,
                    )
                    for g in goldens
                ],
            )
        )

    rules = await repo.list_rules(domain_id=domain.id)
    rule_items = [
        YamlBusinessRuleItem(
            code=r.code,
            dataset_code=ds_code_by_id.get(r.dataset_id) if r.dataset_id else None,
            title=r.title,
            rule_text=r.rule_text,
            rule_type=r.rule_type,
            sql_expr=r.sql_expr,
            triggers=list(r.triggers_json or []),
            metadata=dict(r.metadata_json or {}),
            priority=r.priority,
            is_active=r.is_active,
        )
        for r in rules
    ]

    bundle = SemanticYamlBundle(
        version="1.0",
        domain=YamlDomainBlock(
            code=domain.code,
            name=domain.name,
            description=domain.description,
            egress_dlp_level=domain.egress_dlp_level,
            no_egress=domain.no_egress,
            is_active=domain.is_active,
        ),
        datasets=ds_items,
        business_rules=rule_items,
    )
    payload = bundle.model_dump(mode="json", exclude_none=True)
    yaml_text = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
    counts = {
        "datasets": len(datasets),
        "metrics": metric_total,
        "dimensions": dim_total,
        "business_rules": len(rules),
        "golden_sqls": golden_total,
    }
    return yaml_text, counts
