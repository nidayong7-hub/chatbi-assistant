"""Business service for Semantic Layer governance CRUD, lifecycle, and 4-Tab projections."""

from __future__ import annotations

import uuid
from typing import Any, Literal, TypeVar

from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.db.models.dashboards import Dashboard, DashboardCard
from app.db.models.datasources import DataSource
from app.db.models.semantic import BusinessRule, Dataset, Dimension, Domain, GoldenSQL, Metric
from app.modules.access.engine import extract_column_names
from app.modules.catalog_policy import column_grants
from app.modules.datasources.service import can_access_datasource
from app.modules.python_metrics.config import PythonConfig
from app.modules.python_metrics.governance import (
    check_columns,
    require_trial,
    revoke_trial,
    snapshot,
)
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.semantic.authz import (
    allowed_domain_filter,
    assert_admin,
    assert_domain_manage,
    assert_domain_read,
)
from app.modules.semantic.dimensions import conflicts, options, reset_index, validate_options
from app.modules.semantic.embeddings import (
    invalidate_dataset_embeddings,
    invalidate_domain_embeddings,
    invalidate_entity_embeddings,
    mark_entity_stale,
)
from app.modules.semantic.repository import SemanticRepository
from app.modules.semantic.retrieval import hybrid_search
from app.modules.semantic.schemas import (
    BusinessRuleCreate,
    BusinessRuleUpdate,
    DatasetCreate,
    DatasetUpdate,
    DimensionCreate,
    DimensionMetadata,
    DimensionOptions,
    DimensionResponse,
    DimensionUiType,
    DimensionUpdate,
    DomainCreate,
    DomainResponse,
    DomainUpdate,
    GoldenSQLCreate,
    GoldenSQLUpdate,
    GoldenSQLVerifyRequest,
    MetricCreate,
    MetricDefinition,
    MetricStatusLabel,
    MetricStatusUpdate,
    MetricUpdate,
    SemanticSearchRequest,
    SemanticSearchResponse,
    SemanticWorkspaceResponse,
    UiBusinessRule,
    UiDimensionEnumItem,
    UiGoldenSqlItem,
    UiGoldenSqlRef,
    UiMetricConfusedRef,
    UiMetricSamplePoint,
    UiSemanticDimension,
    UiSemanticMetric,
    YamlImportRequest,
    YamlImportSummary,
)
from app.modules.semantic.yaml_io import export_domain_yaml, import_yaml_bundle

_METRIC_STATUS_LABELS: dict[str, MetricStatusLabel] = {
    "certified": "已认证",
    "draft": "草稿",
    "deprecated": "已废弃",
}


def _domain_key_for(code: str) -> str:
    lower = code.strip().lower()
    if lower == "sales":
        return "sales"
    if "fin" in lower:
        return "finance"
    if "excel" in lower or "file" in lower:
        return "excel"
    return lower


def _priority_label(priority: int) -> Literal["P0 强制", "P1 高", "P2 中"]:
    if priority <= 10:
        return "P0 强制"
    if priority <= 50:
        return "P1 高"
    return "P2 中"


def check_dataset(ctx: UserSecurityContext, ds: Dataset) -> None:
    from app.core.errors import ForbiddenError

    if not ctx.dataset_allowed(ds.id, ds.domain_id):
        raise ForbiddenError("未授予此数据集", code="DATASET_FORBIDDEN")


T = TypeVar("T", Dimension, Metric)


def _dimension_cls_level(dim: Dimension, scope: dict[str, Any]) -> str:
    """Resolve strictest CLS level for all columns referenced by dim.column_expr (fail-closed)."""
    referenced = extract_column_names(dim.column_expr)
    if referenced is None:
        return "deny"
    unclassified = {str(c).casefold() for c in (scope.get("unclassified_columns") or ())}
    if referenced.intersection(unclassified):
        return "deny"
    cols = {str(k).casefold(): str(v) for k, v in (scope.get("columns") or {}).items()}
    if not cols:
        return "allow" if not unclassified else "deny"
    severity = {"allow": 0, "mask_partial": 1, "deny": 2}
    worst = "allow"
    for col_key in referenced:
        lv = cols.get(col_key, "deny")
        if severity.get(lv, 2) > severity[worst]:
            worst = lv
    return worst


def scrub_examples(row: T, ctx: UserSecurityContext) -> T:  # noqa: UP047 - Python 3.11
    """Enforce row-level example scrubbing AND independent column-level CLS (fail-closed)."""
    scope = (ctx.scopes or {}).get(row.dataset_id)
    if not scope:
        # Missing dataset scope -> fail closed: strip all examples and sensitive metadata.
        from sqlalchemy import inspect

        projected = type(row)(
            **{c.key: getattr(row, c.key) for c in inspect(type(row)).column_attrs}
        )
        projected.metadata_json = {}
        if isinstance(projected, Dimension):
            projected.enum_values_json = []
            projected.is_sensitive = True
            projected.synonyms_json = [
                s for s in (projected.synonyms_json or []) if "=" not in str(s)
            ]
        return projected
    row_restricted = scope.get("row_mode") != "all_rows"
    col_cls = _dimension_cls_level(row, scope) if isinstance(row, Dimension) else "allow"
    col_restricted = col_cls in ("deny", "mask_partial")
    if not row_restricted and not col_restricted:
        return row
    # Return a separate, unmapped-to-this-session instance for response serialization.
    from sqlalchemy import inspect

    projected = type(row)(**{c.key: getattr(row, c.key) for c in inspect(type(row)).column_attrs})
    if col_restricted or row_restricted:
        projected.metadata_json = {}
    if isinstance(projected, Dimension):
        projected.enum_values_json = []
        if col_restricted:
            projected.is_sensitive = True
            projected.synonyms_json = [
                s for s in (projected.synonyms_json or []) if "=" not in str(s)
            ]
    return projected


class SemanticService:
    def __init__(self, repo: SemanticRepository, *, settings: Settings | None = None) -> None:
        self._repo = repo
        self._settings = settings

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def _require_domain(
        self, domain_id: uuid.UUID, *, tenant_id: uuid.UUID | None = None
    ) -> Domain:
        domain = await self._repo.get_domain_by_id(domain_id, tenant_id=tenant_id)
        if domain is None:
            raise NotFoundError("Semantic domain not found", code="DOMAIN_NOT_FOUND")
        return domain

    async def _require_dataset(
        self, dataset_id: uuid.UUID, *, tenant_id: uuid.UUID | None = None
    ) -> Dataset:
        dataset = await self._repo.get_dataset_by_id(dataset_id, tenant_id=tenant_id)
        if dataset is None:
            raise NotFoundError("Dataset not found", code="DATASET_NOT_FOUND")
        return dataset

    # ------------------------------------------------------------------
    # Domains
    # ------------------------------------------------------------------
    async def list_domains(
        self, ctx: UserSecurityContext, *, active_only: bool = False
    ) -> list[Domain]:
        return await self._repo.list_domains(
            tenant_id=ctx.effective_tenant_id,
            allowed_domain_ids=allowed_domain_filter(ctx),
            active_only=active_only,
        )

    async def get_domain(self, domain_id: uuid.UUID, ctx: UserSecurityContext) -> Domain:
        domain = await self._require_domain(domain_id, tenant_id=ctx.effective_tenant_id)
        assert_domain_read(ctx, domain.id)
        return domain

    async def create_domain(self, payload: DomainCreate, ctx: UserSecurityContext) -> Domain:
        assert_admin(ctx, "create semantic domains")
        tenant_id = ctx.effective_tenant_id
        existing = await self._repo.get_domain_by_code(payload.code, tenant_id=tenant_id)
        if existing is not None:
            raise ConflictError(
                f"Domain code '{payload.code}' already exists",
                code="DOMAIN_EXISTS",
            )
        domain = Domain(
            tenant_id=tenant_id,
            code=payload.code,
            name=payload.name,
            description=payload.description,
            egress_dlp_level=payload.egress_dlp_level,
            no_egress=payload.no_egress,
            is_active=payload.is_active,
            owner_id=ctx.user_id,
        )
        self._repo.add(domain)
        await self._repo.commit()
        await self._repo.refresh(domain)
        return domain

    async def update_domain(
        self, domain_id: uuid.UUID, payload: DomainUpdate, ctx: UserSecurityContext
    ) -> Domain:
        domain = await self._require_domain(domain_id, tenant_id=ctx.effective_tenant_id)
        assert_admin(ctx, "update semantic domains")
        for field in ("name", "description", "egress_dlp_level", "no_egress", "is_active"):
            val = getattr(payload, field)
            if val is not None:
                setattr(domain, field, val)
        if payload.is_active is False or payload.no_egress is True:
            await invalidate_domain_embeddings(
                self._repo.session, domain_id=domain.id, tenant_id=ctx.effective_tenant_id
            )
        await self._repo.commit()
        await self._repo.refresh(domain)
        return domain

    async def delete_domain(
        self, domain_id: uuid.UUID, ctx: UserSecurityContext, *, force: bool = False
    ) -> None:
        tenant_id = ctx.effective_tenant_id
        domain = await self._require_domain(domain_id, tenant_id=tenant_id)
        assert_admin(ctx, "delete semantic domains")
        datasets = await self._repo.list_datasets(tenant_id=tenant_id, domain_id=domain.id)
        rules = await self._repo.list_rules(tenant_id=tenant_id, domain_id=domain.id)
        if (datasets or rules) and not force:
            raise ConflictError(
                f"Domain '{domain.code}' still contains {len(datasets)} dataset(s) and "
                f"{len(rules)} business rule(s). Pass force=true to cascade delete.",
                code="DOMAIN_NOT_EMPTY",
            )
        # Drop references before deleting datasets (RESTRICT), including on SQLite.
        board_ids = select(Dashboard.id).where(
            Dashboard.tenant_id == tenant_id, Dashboard.domain_id == domain.id
        )
        await self._repo.session.execute(
            delete(DashboardCard).where(
                DashboardCard.tenant_id == tenant_id,
                DashboardCard.dashboard_id.in_(board_ids),
            )
        )
        await self._repo.session.execute(
            delete(Dashboard).where(
                Dashboard.tenant_id == tenant_id, Dashboard.domain_id == domain.id
            )
        )
        await invalidate_domain_embeddings(
            self._repo.session,
            domain_id=domain.id,
            tenant_id=tenant_id,
            delete_rows=True,
        )
        if force:
            # Explicit ORM cascade so SQLite (without PRAGMA foreign_keys) behaves like PG.
            for rule in rules:
                await self._repo.delete(rule)
            for ds in datasets:
                for m in await self._repo.list_metrics(tenant_id=tenant_id, dataset_id=ds.id):
                    await self._repo.delete(m)
                for dim in await self._repo.list_dimensions(tenant_id=tenant_id, dataset_id=ds.id):
                    await self._repo.delete(dim)
                for gs in await self._repo.list_golden_sqls(tenant_id=tenant_id, dataset_id=ds.id):
                    await self._repo.delete(gs)
                await self._repo.delete(ds)
            await self._repo.flush()
        await self._repo.delete(domain)
        await self._repo.commit()

    # ------------------------------------------------------------------
    # Datasets
    # ------------------------------------------------------------------
    async def list_datasets(
        self,
        ctx: UserSecurityContext,
        *,
        domain_id: uuid.UUID | None = None,
        datasource_id: uuid.UUID | None = None,
        active_only: bool = False,
    ) -> list[Dataset]:
        if domain_id is not None:
            assert_domain_read(ctx, domain_id)
        items = await self._repo.list_datasets(
            tenant_id=ctx.effective_tenant_id,
            allowed_domain_ids=allowed_domain_filter(ctx),
            domain_id=domain_id,
            datasource_id=datasource_id,
            active_only=active_only,
        )
        return [v for v in items if v.id is None or v.id in (ctx.scopes or {})]

    async def get_dataset(self, dataset_id: uuid.UUID, ctx: UserSecurityContext) -> Dataset:
        ds = await self._require_dataset(dataset_id, tenant_id=ctx.effective_tenant_id)
        check_dataset(ctx, ds)
        return ds

    async def create_dataset(self, payload: DatasetCreate, ctx: UserSecurityContext) -> Dataset:
        tenant_id = ctx.effective_tenant_id
        await self._require_domain(payload.domain_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, payload.domain_id)
        if (
            await self._repo.get_datasource_by_id(payload.datasource_id, tenant_id=tenant_id)
            is None
        ):
            raise NotFoundError("Datasource not found", code="DATASOURCE_NOT_FOUND")
        if await self._repo.get_dataset_by_domain_code(payload.domain_id, payload.code) is not None:
            raise ConflictError(
                f"Dataset code '{payload.code}' already exists in this domain",
                code="DATASET_EXISTS",
            )
        ds = Dataset(
            tenant_id=tenant_id,
            domain_id=payload.domain_id,
            datasource_id=payload.datasource_id,
            code=payload.code,
            name=payload.name,
            description=payload.description,
            source_schema=payload.source_schema,
            source_table=payload.source_table,
            base_sql=payload.base_sql,
            default_time_column=payload.default_time_column,
            allow_track2_sql=payload.allow_track2_sql,
            egress_dlp_level=payload.egress_dlp_level,
            no_egress=payload.no_egress,
            columns_json=payload.columns_json,
            is_active=payload.is_active,
        )
        self._repo.add(ds)
        try:
            await self._repo.flush()
            from app.modules.access.engine import register_dataset_classified_columns

            init_cols = [
                str(c["name"])
                for c in (ds.columns_json or [])
                if isinstance(c, dict) and c.get("name")
            ]
            if init_cols:
                await register_dataset_classified_columns(
                    self._repo.session,
                    tenant_id=tenant_id,
                    dataset_id=ds.id,
                    column_names=init_cols,
                )
            await self._repo.commit()
        except IntegrityError as exc:
            raise ConflictError(
                "Dataset conflicts with existing record", code="DATASET_CONFLICT"
            ) from exc
        await self._repo.refresh(ds)
        return ds

    async def update_dataset(
        self, dataset_id: uuid.UUID, payload: DatasetUpdate, ctx: UserSecurityContext
    ) -> Dataset:
        tenant_id = ctx.effective_tenant_id
        ds = await self._require_dataset(dataset_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, ds.domain_id)
        if payload.no_egress is False and ds.no_egress is True:
            assert_admin(ctx, "disable no_egress protection on a dataset")
        binding_changed = any(
            getattr(payload, field) is not None and getattr(payload, field) != getattr(ds, field)
            for field in ("datasource_id", "source_table", "source_schema", "base_sql")
        )
        if binding_changed:
            # Changing physical binding requires governance:manage (admin) and resets old grants.
            assert_admin(ctx, "change a dataset's physical binding")
            for bound in await self._repo.list_dimensions(tenant_id=tenant_id, dataset_id=ds.id):
                if bound.value_mode == "open_entity":
                    await reset_index(self._repo.session, bound)
        if payload.datasource_id is not None:
            if (
                await self._repo.get_datasource_by_id(payload.datasource_id, tenant_id=tenant_id)
                is None
            ):
                raise NotFoundError("Datasource not found", code="DATASOURCE_NOT_FOUND")
            ds.datasource_id = payload.datasource_id
        effective_schema = (
            payload.source_schema if payload.source_schema is not None else ds.source_schema
        )
        if (
            payload.is_active is True
            and ds.is_active is False
            and not (effective_schema and effective_schema.strip())
        ):
            raise ConflictError(
                f"Dataset '{ds.code}' cannot be reactivated without an explicit source_schema. "
                "Bind source_schema before setting is_active=true.",
                code="DATASET_SCHEMA_REQUIRED_TO_ACTIVATE",
            )
        for field in (
            "name",
            "description",
            "source_schema",
            "source_table",
            "base_sql",
            "default_time_column",
            "allow_track2_sql",
            "egress_dlp_level",
            "no_egress",
            "columns_json",
            "is_active",
        ):
            val = getattr(payload, field)
            if val is not None:
                setattr(ds, field, val)
        if binding_changed:
            from app.modules.access.engine import invalidate_dataset_policies

            await invalidate_dataset_policies(
                self._repo.session,
                tenant_id=tenant_id,
                dataset_id=ds.id,
                actor=ctx.username,
            )
        if payload.is_active is False or payload.no_egress is True:
            await invalidate_dataset_embeddings(
                self._repo.session, dataset_id=ds.id, tenant_id=tenant_id
            )
        else:
            await mark_entity_stale(
                self._repo.session,
                entity_type="dataset",
                entity_id=ds.id,
                tenant_id=tenant_id,
            )
        await self._repo.commit()
        await self._repo.refresh(ds)
        return ds

    async def delete_dataset(self, dataset_id: uuid.UUID, ctx: UserSecurityContext) -> None:
        tenant_id = ctx.effective_tenant_id
        ds = await self._require_dataset(dataset_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, ds.domain_id)
        if await self._repo.session.scalar(
            select(DashboardCard.id).where(
                DashboardCard.tenant_id == tenant_id,
                DashboardCard.dataset_id == ds.id,
            )
        ):
            raise ConflictError("请先移除引用该资源的看板卡片", code="DASHBOARD_IN_USE")
        await invalidate_dataset_embeddings(
            self._repo.session,
            dataset_id=ds.id,
            tenant_id=tenant_id,
            delete_rows=True,
        )
        await self._repo.delete(ds)
        await self._repo.commit()

    # ------------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------------
    async def list_metrics(
        self,
        ctx: UserSecurityContext,
        *,
        domain_id: uuid.UUID | None = None,
        dataset_id: uuid.UUID | None = None,
        status: str | None = None,
    ) -> list[Metric]:
        tenant_id = ctx.effective_tenant_id
        if domain_id is not None:
            assert_domain_read(ctx, domain_id)
        if dataset_id is not None:
            ds = await self._require_dataset(dataset_id, tenant_id=tenant_id)
            check_dataset(ctx, ds)
        items = await self._repo.list_metrics(
            tenant_id=tenant_id,
            allowed_domain_ids=allowed_domain_filter(ctx),
            domain_id=domain_id,
            dataset_id=dataset_id,
            status=status,
        )
        return [scrub_examples(v, ctx) for v in items if v.dataset_id in (ctx.scopes or {})]

    async def get_metric(self, metric_id: uuid.UUID, ctx: UserSecurityContext) -> Metric:
        tenant_id = ctx.effective_tenant_id
        m = await self._repo.get_metric_by_id(metric_id, tenant_id=tenant_id)
        if m is None:
            raise NotFoundError("Metric not found", code="METRIC_NOT_FOUND")
        ds = await self._require_dataset(m.dataset_id, tenant_id=tenant_id)
        check_dataset(ctx, ds)
        return scrub_examples(m, ctx)

    async def create_metric(self, payload: MetricCreate, ctx: UserSecurityContext) -> Metric:
        tenant_id = ctx.effective_tenant_id
        ds = await self._require_dataset(payload.dataset_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, ds.domain_id)
        if payload.status == "certified":
            assert_admin(ctx, "publish certified metrics")
        if await self._repo.get_metric_by_dataset_code(ds.id, payload.code) is not None:
            raise ConflictError(
                f"Metric code '{payload.code}' already exists in this dataset",
                code="METRIC_EXISTS",
            )
        if payload.python_config:
            check_columns(payload.code, payload.python_config, ds.columns_json)
            if payload.status == "certified":
                await require_trial(self._repo.session, ds, payload.code, payload.python_config)
        m = Metric(
            tenant_id=tenant_id,
            compute_mode=payload.compute_mode,
            python_config=payload.python_config.model_dump() if payload.python_config else None,
            dataset_id=ds.id,
            code=payload.code,
            name=payload.name,
            description=payload.description,
            expression_sql=payload.expression_sql,
            agg_type=payload.agg_type,
            unit=payload.unit,
            status=payload.status,
            version=payload.version,
            no_egress=payload.no_egress,
            synonyms_json=payload.synonyms_json,
            metadata_json=payload.metadata_json,
            is_active=payload.is_active,
        )
        self._repo.add(m)
        await self._repo.commit()
        await self._repo.refresh(m)
        return m

    async def update_metric(
        self, metric_id: uuid.UUID, payload: MetricUpdate, ctx: UserSecurityContext
    ) -> Metric:
        tenant_id = ctx.effective_tenant_id
        m = await self._repo.get_metric_by_id(metric_id, tenant_id=tenant_id, lock=True)
        if m is None:
            raise NotFoundError("Metric not found", code="METRIC_NOT_FOUND")
        ds = await self._require_dataset(m.dataset_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, ds.domain_id)
        if payload.no_egress is False and m.no_egress is True:
            assert_admin(ctx, "disable no_egress protection on a metric")
        mode = payload.compute_mode or m.compute_mode
        try:
            definition = MetricDefinition.model_validate(
                {
                    "compute_mode": mode,
                    "expression_sql": payload.expression_sql
                    if payload.expression_sql is not None
                    else ("" if mode == "python" else m.expression_sql),
                    "python_config": payload.python_config
                    if payload.python_config is not None
                    else (m.python_config if mode == "python" else None),
                }
            )
        except ValidationError as exc:
            raise BadRequestError("指标计算配置无效", code="METRIC_DEFINITION") from exc
        config = definition.python_config
        if config:
            check_columns(m.code, config, ds.columns_json)
        config_json = config.model_dump() if config else None
        if mode != m.compute_mode or config_json != m.python_config:
            snapshot(m)
        m.compute_mode = mode
        m.python_config = config_json
        m.expression_sql = definition.expression_sql
        for field in (
            "name",
            "description",
            "agg_type",
            "unit",
            "version",
            "no_egress",
            "synonyms_json",
            "metadata_json",
            "is_active",
        ):
            val = getattr(payload, field)
            if val is not None:
                setattr(m, field, val)
        if payload.is_active is False or payload.no_egress is True:
            await invalidate_entity_embeddings(
                self._repo.session,
                entity_type="metric",
                entity_id=m.id,
                tenant_id=tenant_id,
            )
        else:
            await mark_entity_stale(
                self._repo.session,
                entity_type="metric",
                entity_id=m.id,
                tenant_id=tenant_id,
            )
        await self._repo.commit()
        await self._repo.refresh(m)
        return m

    async def update_metric_status(
        self, metric_id: uuid.UUID, payload: MetricStatusUpdate, ctx: UserSecurityContext
    ) -> Metric:
        assert_admin(ctx, "change metric certification status")
        tenant_id = ctx.effective_tenant_id
        m = await self._repo.get_metric_by_id(metric_id, tenant_id=tenant_id, lock=True)
        if m is None:
            raise NotFoundError("Metric not found", code="METRIC_NOT_FOUND")
        if payload.status == "certified" and m.compute_mode == "python":
            ds = await self._require_dataset(m.dataset_id, tenant_id=tenant_id)
            await require_trial(
                self._repo.session, ds, m.code, PythonConfig.model_validate(m.python_config)
            )
        m.status = payload.status
        if payload.version is not None:
            m.version = payload.version
        meta = dict(m.metadata_json or {})
        if payload.change_note is not None:
            meta["change_note"] = payload.change_note
        if payload.replaced_by is not None:
            meta["replaced_by"] = payload.replaced_by
        m.metadata_json = meta
        if m.compute_mode == "python" and payload.status != "certified":
            await invalidate_entity_embeddings(
                self._repo.session,
                entity_type="metric",
                entity_id=m.id,
                tenant_id=tenant_id,
            )
        else:
            await mark_entity_stale(
                self._repo.session,
                entity_type="metric",
                entity_id=m.id,
                tenant_id=tenant_id,
            )
        await self._repo.commit()
        await self._repo.refresh(m)
        return m

    async def delete_metric(self, metric_id: uuid.UUID, ctx: UserSecurityContext) -> None:
        tenant_id = ctx.effective_tenant_id
        m = await self._repo.get_metric_by_id(metric_id, tenant_id=tenant_id, lock=True)
        if m is None:
            raise NotFoundError("Metric not found", code="METRIC_NOT_FOUND")
        ds = await self._require_dataset(m.dataset_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, ds.domain_id)
        if await self._repo.session.scalar(
            select(DashboardCard.id).where(
                DashboardCard.tenant_id == tenant_id,
                DashboardCard.metric_id == m.id,
            )
        ):
            raise ConflictError("请先移除引用该资源的看板卡片", code="DASHBOARD_IN_USE")
        await revoke_trial(self._repo.session, ds, m.code)
        await invalidate_entity_embeddings(
            self._repo.session,
            entity_type="metric",
            entity_id=m.id,
            tenant_id=tenant_id,
            delete_rows=True,
        )
        await self._repo.delete(m)
        await self._repo.commit()

    # ------------------------------------------------------------------
    # Dimensions
    # ------------------------------------------------------------------
    async def list_dimensions(
        self,
        ctx: UserSecurityContext,
        *,
        domain_id: uuid.UUID | None = None,
        dataset_id: uuid.UUID | None = None,
    ) -> list[Dimension]:
        tenant_id = ctx.effective_tenant_id
        if domain_id is not None:
            assert_domain_read(ctx, domain_id)
        if dataset_id is not None:
            ds = await self._require_dataset(dataset_id, tenant_id=tenant_id)
            check_dataset(ctx, ds)
        items = await self._repo.list_dimensions(
            tenant_id=tenant_id,
            allowed_domain_ids=allowed_domain_filter(ctx),
            domain_id=domain_id,
            dataset_id=dataset_id,
        )
        return [
            scrub_examples(v, ctx)
            for v in items
            if v.dataset_id in (ctx.scopes or {})
            and _dimension_cls_level(v, (ctx.scopes or {})[v.dataset_id]) != "deny"
        ]

    async def get_dimension(self, dimension_id: uuid.UUID, ctx: UserSecurityContext) -> Dimension:
        tenant_id = ctx.effective_tenant_id
        dim = await self._repo.get_dimension_by_id(dimension_id, tenant_id=tenant_id)
        if dim is None:
            raise NotFoundError("Dimension not found", code="DIMENSION_NOT_FOUND")
        ds = await self._require_dataset(dim.dataset_id, tenant_id=tenant_id)
        check_dataset(ctx, ds)
        scope = (ctx.scopes or {}).get(dim.dataset_id, {})
        if _dimension_cls_level(dim, scope) == "deny":
            raise ForbiddenError("该维度关联列已被列级策略隐藏", code="CLS_COLUMN_DENIED")
        return scrub_examples(dim, ctx)

    async def create_dimension(
        self, payload: DimensionCreate, ctx: UserSecurityContext
    ) -> Dimension:
        tenant_id = ctx.effective_tenant_id
        ds = await self._require_dataset(payload.dataset_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, ds.domain_id)
        if await self._repo.get_dimension_by_dataset_code(ds.id, payload.code) is not None:
            raise ConflictError(
                f"Dimension code '{payload.code}' already exists in this dataset",
                code="DIMENSION_EXISTS",
            )
        config = options(
            payload, payload.metadata_json, payload.enum_values_json, payload.is_time_dimension
        )
        validate_options(config)
        dim = Dimension(
            **config,
            tenant_id=tenant_id,
            dataset_id=ds.id,
            code=payload.code,
            name=payload.name,
            description=payload.description,
            column_expr=payload.column_expr,
            data_type=payload.data_type,
            is_time_dimension=config["value_mode"] == "time",
            is_sensitive=payload.is_sensitive,
            no_egress=payload.no_egress,
            enum_values_json=payload.enum_values_json if config["value_mode"] == "enum" else [],
            synonyms_json=payload.synonyms_json,
            metadata_json={
                k: v
                for k, v in payload.metadata_json.items()
                if config["value_mode"] == "enum" or k != "enum_items"
            },
            is_active=payload.is_active,
        )
        self._repo.add(dim)
        await self._repo.commit()
        await self._repo.refresh(dim)
        return dim

    async def update_dimension(
        self, dimension_id: uuid.UUID, payload: DimensionUpdate, ctx: UserSecurityContext
    ) -> Dimension:
        tenant_id = ctx.effective_tenant_id
        dim = await self._repo.get_dimension_by_id(dimension_id, tenant_id=tenant_id)
        if dim is None:
            raise NotFoundError("Dimension not found", code="DIMENSION_NOT_FOUND")
        ds = await self._require_dataset(dim.dataset_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, ds.domain_id)
        if payload.no_egress is False and dim.no_egress is True:
            assert_admin(ctx, "disable no_egress protection on a dimension")
        updates = payload.model_dump(exclude_unset=True)
        if (
            "value_mode" not in updates
            and payload.is_time_dimension is not None
            and (payload.is_time_dimension or dim.value_mode == "time")
        ):
            updates["value_mode"] = "time" if payload.is_time_dimension else "enum"
        expr_changed = "column_expr" in updates and updates["column_expr"] != dim.column_expr
        if any(
            k in updates and updates[k] != getattr(dim, k)
            for k in (
                "column_expr",
                "value_mode",
                "sync_source_table",
                "sync_source_column",
                "sync_max_values",
            )
        ):
            await reset_index(self._repo.session, dim)
        for field, val in updates.items():
            if val is not None or field in {
                "sync_source_table",
                "sync_source_column",
                "default_time_granularity",
            }:
                setattr(dim, field, val)
        dim.is_time_dimension = dim.value_mode == "time"
        if dim.value_mode != "enum" or expr_changed:
            dim.enum_values_json = []
            dim.metadata_json = {k: v for k, v in dim.metadata_json.items() if k != "enum_items"}
        validate_options(DimensionOptions.model_validate(dim, from_attributes=True).model_dump())
        if dim.is_active is False or dim.no_egress is True or dim.is_sensitive is True:
            await invalidate_entity_embeddings(
                self._repo.session,
                entity_type="dimension",
                entity_id=dim.id,
                tenant_id=tenant_id,
            )
        else:
            await mark_entity_stale(
                self._repo.session,
                entity_type="dimension",
                entity_id=dim.id,
                tenant_id=tenant_id,
            )
        await self._repo.commit()
        await self._repo.refresh(dim)
        return dim

    async def dimension_response(
        self, dim: Dimension, ctx: UserSecurityContext | None = None
    ) -> DimensionResponse:
        ds = await self._require_dataset(dim.dataset_id, tenant_id=dim.tenant_id)
        safe_dim = scrub_examples(dim, ctx) if ctx is not None else dim
        response = DimensionResponse.model_validate(safe_dim)
        domain_dims = await self._repo.list_dimensions(
            tenant_id=dim.tenant_id, domain_id=ds.domain_id
        )
        if ctx is not None:
            scopes = ctx.scopes or {}
            domain_dims = [
                d
                for d in domain_dims
                if _dimension_cls_level(d, scopes.get(d.dataset_id, {})) == "allow"
                and scopes.get(d.dataset_id, {}).get("row_mode") == "all_rows"
            ]
        response.value_conflicts = conflicts(domain_dims)
        return response

    async def delete_dimension(self, dimension_id: uuid.UUID, ctx: UserSecurityContext) -> None:
        tenant_id = ctx.effective_tenant_id
        dim = await self._repo.get_dimension_by_id(dimension_id, tenant_id=tenant_id)
        if dim is None:
            raise NotFoundError("Dimension not found", code="DIMENSION_NOT_FOUND")
        ds = await self._require_dataset(dim.dataset_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, ds.domain_id)
        cards = await self._repo.session.scalars(
            select(DashboardCard).where(
                DashboardCard.tenant_id == tenant_id,
                DashboardCard.dataset_id == ds.id,
            )
        )
        if any(
            str(dim.id) in card.options_json.get("dimension_ids", [])
            or str(dim.id) == card.options_json.get("time_dimension_id")
            for card in cards
        ):
            raise ConflictError("请先移除引用该维度的看板卡片", code="DASHBOARD_IN_USE")
        await invalidate_entity_embeddings(
            self._repo.session,
            entity_type="dimension",
            entity_id=dim.id,
            tenant_id=tenant_id,
            delete_rows=True,
        )
        await self._repo.delete(dim)
        await self._repo.commit()

    # ------------------------------------------------------------------
    # BusinessRules
    # ------------------------------------------------------------------
    async def list_rules(
        self,
        ctx: UserSecurityContext,
        *,
        domain_id: uuid.UUID | None = None,
        dataset_id: uuid.UUID | None = None,
        rule_type: str | None = None,
        is_active: bool | None = None,
    ) -> list[BusinessRule]:
        tenant_id = ctx.effective_tenant_id
        if domain_id is not None:
            assert_domain_read(ctx, domain_id)
        if dataset_id is not None:
            ds = await self._require_dataset(dataset_id, tenant_id=tenant_id)
            check_dataset(ctx, ds)
        items = await self._repo.list_rules(
            tenant_id=tenant_id,
            allowed_domain_ids=allowed_domain_filter(ctx),
            domain_id=domain_id,
            dataset_id=dataset_id,
            rule_type=rule_type,
            is_active=is_active,
        )
        return [v for v in items if v.dataset_id is None or v.dataset_id in (ctx.scopes or {})]

    async def get_rule(self, rule_id: uuid.UUID, ctx: UserSecurityContext) -> BusinessRule:
        tenant_id = ctx.effective_tenant_id
        rule = await self._repo.get_rule_by_id(rule_id, tenant_id=tenant_id)
        if rule is None:
            raise NotFoundError("Business rule not found", code="RULE_NOT_FOUND")
        assert_domain_read(ctx, rule.domain_id)
        if rule.dataset_id:
            check_dataset(ctx, await self._require_dataset(rule.dataset_id, tenant_id=tenant_id))
        return rule

    async def create_rule(
        self, payload: BusinessRuleCreate, ctx: UserSecurityContext
    ) -> BusinessRule:
        tenant_id = ctx.effective_tenant_id
        await self._require_domain(payload.domain_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, payload.domain_id)
        if payload.dataset_id is not None:
            ds = await self._require_dataset(payload.dataset_id, tenant_id=tenant_id)
            if ds.domain_id != payload.domain_id:
                raise ConflictError(
                    "Dataset does not belong to the specified domain",
                    code="DATASET_DOMAIN_MISMATCH",
                )
        if payload.code:
            dup = await self._repo.get_rule_by_domain_code(payload.domain_id, payload.code)
            if dup is not None:
                raise ConflictError(
                    f"Business rule code '{payload.code}' already exists in this domain",
                    code="RULE_EXISTS",
                )
        rule = BusinessRule(
            tenant_id=tenant_id,
            domain_id=payload.domain_id,
            dataset_id=payload.dataset_id,
            code=payload.code,
            title=payload.title,
            rule_text=payload.rule_text,
            rule_type=payload.rule_type,
            sql_expr=payload.sql_expr,
            triggers_json=payload.triggers_json,
            metadata_json=payload.metadata_json,
            priority=payload.priority,
            is_active=payload.is_active,
        )
        self._repo.add(rule)
        await self._repo.commit()
        await self._repo.refresh(rule)
        return rule

    async def update_rule(
        self, rule_id: uuid.UUID, payload: BusinessRuleUpdate, ctx: UserSecurityContext
    ) -> BusinessRule:
        tenant_id = ctx.effective_tenant_id
        rule = await self._repo.get_rule_by_id(rule_id, tenant_id=tenant_id)
        if rule is None:
            raise NotFoundError("Business rule not found", code="RULE_NOT_FOUND")
        await assert_domain_manage(self._repo.session, ctx, rule.domain_id)
        if payload.dataset_id is not None:
            ds = await self._require_dataset(payload.dataset_id, tenant_id=tenant_id)
            if ds.domain_id != rule.domain_id:
                raise ConflictError(
                    "Dataset does not belong to the rule's domain",
                    code="DATASET_DOMAIN_MISMATCH",
                )
            rule.dataset_id = payload.dataset_id
        for field in (
            "code",
            "title",
            "rule_text",
            "rule_type",
            "sql_expr",
            "triggers_json",
            "metadata_json",
            "priority",
            "is_active",
        ):
            val = getattr(payload, field)
            if val is not None:
                setattr(rule, field, val)
        if payload.is_active is False:
            await invalidate_entity_embeddings(
                self._repo.session,
                entity_type="business_rule",
                entity_id=rule.id,
                tenant_id=tenant_id,
            )
        else:
            await mark_entity_stale(
                self._repo.session,
                entity_type="business_rule",
                entity_id=rule.id,
                tenant_id=tenant_id,
            )
        await self._repo.commit()
        await self._repo.refresh(rule)
        return rule

    async def delete_rule(self, rule_id: uuid.UUID, ctx: UserSecurityContext) -> None:
        tenant_id = ctx.effective_tenant_id
        rule = await self._repo.get_rule_by_id(rule_id, tenant_id=tenant_id)
        if rule is None:
            raise NotFoundError("Business rule not found", code="RULE_NOT_FOUND")
        await assert_domain_manage(self._repo.session, ctx, rule.domain_id)
        await invalidate_entity_embeddings(
            self._repo.session,
            entity_type="business_rule",
            entity_id=rule.id,
            tenant_id=tenant_id,
            delete_rows=True,
        )
        await self._repo.delete(rule)
        await self._repo.commit()

    # ------------------------------------------------------------------
    # GoldenSQLs
    # ------------------------------------------------------------------
    async def list_golden_sqls(
        self,
        ctx: UserSecurityContext,
        *,
        domain_id: uuid.UUID | None = None,
        dataset_id: uuid.UUID | None = None,
        status: str | None = None,
        is_verified: bool | None = None,
    ) -> list[GoldenSQL]:
        tenant_id = ctx.effective_tenant_id
        if domain_id is not None:
            assert_domain_read(ctx, domain_id)
        if dataset_id is not None:
            ds = await self._require_dataset(dataset_id, tenant_id=tenant_id)
            check_dataset(ctx, ds)
        items = await self._repo.list_golden_sqls(
            tenant_id=tenant_id,
            allowed_domain_ids=allowed_domain_filter(ctx),
            domain_id=domain_id,
            dataset_id=dataset_id,
            status=status,
            is_verified=is_verified,
        )
        return [v for v in items if v.dataset_id is None or v.dataset_id in (ctx.scopes or {})]

    async def get_golden_sql(self, golden_sql_id: uuid.UUID, ctx: UserSecurityContext) -> GoldenSQL:
        tenant_id = ctx.effective_tenant_id
        gs = await self._repo.get_golden_sql_by_id(golden_sql_id, tenant_id=tenant_id)
        if gs is None:
            raise NotFoundError("Golden SQL not found", code="GOLDEN_SQL_NOT_FOUND")
        ds = await self._require_dataset(gs.dataset_id, tenant_id=tenant_id)
        check_dataset(ctx, ds)
        return gs

    async def create_golden_sql(
        self, payload: GoldenSQLCreate, ctx: UserSecurityContext
    ) -> GoldenSQL:
        tenant_id = ctx.effective_tenant_id
        ds = await self._require_dataset(payload.dataset_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, ds.domain_id)
        if payload.is_verified or payload.status == "verified":
            assert_admin(ctx, "create pre-verified Golden SQL entries")
        if payload.code:
            dup = await self._repo.get_golden_sql_by_dataset_code(ds.id, payload.code)
            if dup is not None:
                raise ConflictError(
                    f"Golden SQL code '{payload.code}' already exists in this dataset",
                    code="GOLDEN_SQL_EXISTS",
                )
        gs = GoldenSQL(
            tenant_id=tenant_id,
            dataset_id=ds.id,
            code=payload.code,
            question=payload.question,
            dialect=payload.dialect,
            sql_text=payload.sql_text,
            spec_json=payload.spec_json,
            tags_json=payload.tags_json,
            variants_json=payload.variants_json,
            metric_codes_json=payload.metric_codes_json,
            source=payload.source,
            status=payload.status,
            is_verified=payload.is_verified,
            created_by=ctx.user_id,
        )
        self._repo.add(gs)
        await self._repo.commit()
        await self._repo.refresh(gs)
        return gs

    async def update_golden_sql(
        self, golden_sql_id: uuid.UUID, payload: GoldenSQLUpdate, ctx: UserSecurityContext
    ) -> GoldenSQL:
        tenant_id = ctx.effective_tenant_id
        gs = await self._repo.get_golden_sql_by_id(golden_sql_id, tenant_id=tenant_id)
        if gs is None:
            raise NotFoundError("Golden SQL not found", code="GOLDEN_SQL_NOT_FOUND")
        ds = await self._require_dataset(gs.dataset_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, ds.domain_id)
        for field in (
            "code",
            "question",
            "dialect",
            "sql_text",
            "spec_json",
            "tags_json",
            "variants_json",
            "metric_codes_json",
            "source",
        ):
            val = getattr(payload, field)
            if val is not None:
                setattr(gs, field, val)
        await mark_entity_stale(
            self._repo.session,
            entity_type="golden_sql",
            entity_id=gs.id,
            tenant_id=tenant_id,
        )
        await self._repo.commit()
        await self._repo.refresh(gs)
        return gs

    async def verify_golden_sql(
        self,
        golden_sql_id: uuid.UUID,
        payload: GoldenSQLVerifyRequest,
        ctx: UserSecurityContext,
    ) -> GoldenSQL:
        assert_admin(ctx, "verify or revoke Golden SQL entries")
        tenant_id = ctx.effective_tenant_id
        gs = await self._repo.get_golden_sql_by_id(golden_sql_id, tenant_id=tenant_id)
        if gs is None:
            raise NotFoundError("Golden SQL not found", code="GOLDEN_SQL_NOT_FOUND")
        gs.is_verified = payload.is_verified
        gs.status = payload.status or ("verified" if payload.is_verified else "pending_review")
        if not gs.is_verified or gs.status in {"draft", "pending_review", "deprecated", "rejected"}:
            await invalidate_entity_embeddings(
                self._repo.session,
                entity_type="golden_sql",
                entity_id=gs.id,
                tenant_id=tenant_id,
            )
        else:
            await mark_entity_stale(
                self._repo.session,
                entity_type="golden_sql",
                entity_id=gs.id,
                tenant_id=tenant_id,
            )
        await self._repo.commit()
        await self._repo.refresh(gs)
        return gs

    async def delete_golden_sql(self, golden_sql_id: uuid.UUID, ctx: UserSecurityContext) -> None:
        tenant_id = ctx.effective_tenant_id
        gs = await self._repo.get_golden_sql_by_id(golden_sql_id, tenant_id=tenant_id)
        if gs is None:
            raise NotFoundError("Golden SQL not found", code="GOLDEN_SQL_NOT_FOUND")
        ds = await self._require_dataset(gs.dataset_id, tenant_id=tenant_id)
        await assert_domain_manage(self._repo.session, ctx, ds.domain_id)
        await invalidate_entity_embeddings(
            self._repo.session,
            entity_type="golden_sql",
            entity_id=gs.id,
            tenant_id=tenant_id,
            delete_rows=True,
        )
        await self._repo.delete(gs)
        await self._repo.commit()

    # ------------------------------------------------------------------
    # YAML Import / Export & Hybrid Search
    # ------------------------------------------------------------------
    async def import_yaml(
        self, payload: YamlImportRequest, ctx: UserSecurityContext
    ) -> YamlImportSummary:
        assert_admin(ctx, "import semantic YAML bundles")
        return await import_yaml_bundle(
            self._repo,
            payload.yaml_content,
            tenant_id=ctx.effective_tenant_id,
            owner_id=ctx.user_id,
            default_datasource_id=payload.default_datasource_id,
            dry_run=payload.dry_run,
            actor_ctx=ctx,
        )

    async def export_yaml(
        self, domain_code: str, ctx: UserSecurityContext
    ) -> tuple[str, dict[str, int]]:
        domain = await self._repo.get_domain_by_code(domain_code, tenant_id=ctx.effective_tenant_id)
        if domain is None:
            raise NotFoundError(
                f"Semantic domain '{domain_code}' not found", code="DOMAIN_NOT_FOUND"
            )
        assert_domain_read(ctx, domain.id)
        ctx.require("results:export")
        tenant_id = ctx.effective_tenant_id
        for dataset in await self._repo.list_datasets(tenant_id=tenant_id, domain_id=domain.id):
            check_dataset(ctx, dataset)
            from app.modules.nl2sql.policy_loader import resolve_dataset_bundle

            bundle = await resolve_dataset_bundle(
                self._repo.session, user_ctx=ctx, dataset_id=dataset.id
            )
            if bundle.cls_rules or bundle.rls_rules:
                from app.core.errors import ForbiddenError

                raise ForbiddenError("受保护的数据集不能整域导出")
        return await export_domain_yaml(self._repo, domain)

    async def search(
        self, payload: SemanticSearchRequest, ctx: UserSecurityContext
    ) -> SemanticSearchResponse:
        tenant_id = ctx.effective_tenant_id
        if payload.domain_id is not None:
            assert_domain_read(ctx, payload.domain_id)
        if payload.dataset_id is not None:
            ds = await self._require_dataset(payload.dataset_id, tenant_id=tenant_id)
            check_dataset(ctx, ds)
        all_ds = list(
            (
                await self._repo.session.execute(
                    select(DataSource).where(DataSource.tenant_id == tenant_id)
                )
            )
            .scalars()
            .all()
        )
        allowed_ds_ids = {
            ds.id
            for ds in all_ds
            if can_access_datasource(ds, ctx)
            and (ds.is_active or (ds.connection_meta_json or {}).get("seed_placeholder") is True)
        }
        return await hybrid_search(
            self._repo.session,
            payload,
            tenant_id=tenant_id,
            allowed_domain_ids=allowed_domain_filter(ctx),
            allowed_datasource_ids=allowed_ds_ids,
            allowed_dataset_ids=set(ctx.scopes or {}),
            grants=column_grants(ctx),
            settings=self._settings,
        )

    # ------------------------------------------------------------------
    # 4-Tab Frontend Workspace Projection (aligned with contracts.ts)
    # ------------------------------------------------------------------
    async def get_workspace(
        self, domain_code: str, ctx: UserSecurityContext
    ) -> SemanticWorkspaceResponse:
        tenant_id = ctx.effective_tenant_id
        domain = await self._repo.get_domain_by_code(domain_code, tenant_id=tenant_id)
        if domain is None:
            raise NotFoundError(
                f"Semantic domain '{domain_code}' not found", code="DOMAIN_NOT_FOUND"
            )
        assert_domain_read(ctx, domain.id)
        domain_key = _domain_key_for(domain.code)
        datasets = await self.list_datasets(ctx, domain_id=domain.id)
        ds_by_id = {d.id: d for d in datasets}
        metrics = await self.list_metrics(ctx, domain_id=domain.id)
        dims = await self.list_dimensions(ctx, domain_id=domain.id)
        rules = await self.list_rules(ctx, domain_id=domain.id)
        goldens = await self.list_golden_sqls(ctx, domain_id=domain.id)

        goldens_by_metric: dict[tuple[uuid.UUID, str], list[UiGoldenSqlRef]] = {}
        for g in goldens:
            for mc in g.metric_codes_json or []:
                goldens_by_metric.setdefault((g.dataset_id, mc), []).append(
                    UiGoldenSqlRef(q=g.question, sql=g.sql_text)
                )

        ui_metrics: list[UiSemanticMetric] = []
        for m in metrics:
            ds = ds_by_id.get(m.dataset_id)
            meta = m.metadata_json or {}
            table_name = (
                f"{ds.source_schema}.{ds.source_table}"
                if ds and ds.source_schema
                else (ds.source_table if ds else "")
            )
            confused = [
                UiMetricConfusedRef(
                    targetCode=str(c.get("targetCode", "")),
                    targetName=str(c.get("targetName", "")),
                    diff=str(c.get("diff", "")),
                )
                for c in (meta.get("confused_with") or [])
                if isinstance(c, dict)
            ]
            samples = [
                UiMetricSamplePoint(
                    name=str(p.get("name", "")),
                    val=float(p.get("val", 0)),
                    target=float(p.get("target", 0)),
                )
                for p in (meta.get("sample_series") or [])
                if isinstance(p, dict)
            ]
            ui_metrics.append(
                UiSemanticMetric(
                    recordId=str(m.id),
                    datasetId=str(m.dataset_id),
                    compute_mode=m.compute_mode,
                    python_config=PythonConfig.model_validate(m.python_config)
                    if m.python_config
                    else None,
                    code=m.code,
                    aliases=list(meta.get("aliases") or []),
                    name=m.name,
                    domain=domain.name,
                    domainKey=domain_key,
                    status=_METRIC_STATUS_LABELS.get(m.status, "草稿"),
                    version=m.version,
                    noEgress=bool(
                        m.no_egress or (ds.no_egress if ds else False) or domain.no_egress
                    ),
                    unit=m.unit or "",
                    table=table_name,
                    timeField=str(
                        meta.get("time_field") or (ds.default_time_column if ds else "") or ""
                    ),
                    timeDesc=str(meta.get("time_desc") or ""),
                    synonyms=list(m.synonyms_json or []),
                    bizDef=str(meta.get("biz_def") or m.description),
                    formula=("Python · " + m.python_config["scope"])
                    if m.python_config
                    else str(meta.get("formula") or m.expression_sql),
                    expr=m.expression_sql,
                    defaultFilter=str(m.python_config.get("pre_filter") or "")
                    if m.python_config
                    else str(meta.get("default_filter") or ""),
                    dims=list(meta.get("dims") or []),
                    owner=str(meta.get("owner") or ""),
                    team=str(meta.get("team") or ""),
                    updatedAt=m.updated_at.strftime("%Y-%m-%d") if m.updated_at else "",
                    changeNote=str(meta.get("change_note") or ""),
                    replacedBy=str(meta["replaced_by"]) if meta.get("replaced_by") else None,
                    confusedWith=confused,
                    goldenSqls=goldens_by_metric.get((m.dataset_id, m.code), []),
                    sampleSeries=samples,
                )
            )

        ui_dims: list[UiSemanticDimension] = []
        for dim in dims:
            ds = ds_by_id.get(dim.dataset_id)
            scope = (ctx.scopes or {}).get(dim.dataset_id, {})
            col_cls = _dimension_cls_level(dim, scope)
            if col_cls == "deny":
                continue
            row_restricted = bool(scope and scope.get("row_mode") != "all_rows")
            col_restricted = col_cls == "mask_partial"
            meta = {} if (row_restricted or col_restricted) else (dim.metadata_json or {})
            table_name = (
                f"{ds.source_schema}.{ds.source_table}"
                if ds and ds.source_schema
                else (ds.source_table if ds else "")
            )
            raw_type = str(meta.get("dim_type") or ("time" if dim.is_time_dimension else "enum"))
            dim_type: DimensionUiType = (
                raw_type if raw_type in ("time", "hierarchy", "enum") else "enum"  # type: ignore[assignment]
            )
            safe_enum_values = (
                [] if (row_restricted or col_restricted) else list(dim.enum_values_json or [])
            )
            enum_items = [
                UiDimensionEnumItem(
                    code=str(e.get("code", e)) if isinstance(e, dict) else str(e),
                    label=str(e.get("label", e)) if isinstance(e, dict) else str(e),
                    alias=str(e.get("alias", "")) if isinstance(e, dict) else "",
                    note=str(e.get("note", "")) if isinstance(e, dict) else "",
                )
                for e in (meta.get("enum_items") or safe_enum_values)
                if dim.value_mode == "enum"
            ]
            for item in enum_items:
                if item.label in safe_enum_values and item.code not in safe_enum_values:
                    item.code = item.label
            if dim.value_mode == "enum":
                enum_items.extend(
                    UiDimensionEnumItem(code=v, label=v)
                    for v in safe_enum_values
                    if v not in {e.code for e in enum_items}
                )
            safe_syns = (
                [s for s in (dim.synonyms_json or []) if "=" not in str(s)]
                if col_restricted
                else list(dim.synonyms_json or [])
            )
            ui_dims.append(
                UiSemanticDimension(
                    **DimensionMetadata.model_validate(dim, from_attributes=True).model_dump(),
                    dataset_id=dim.dataset_id,
                    is_sensitive=dim.is_sensitive,
                    no_egress=dim.no_egress,
                    recordId=str(dim.id),
                    code=dim.code,
                    name=dim.name,
                    domain=domain.name,
                    type=dim_type,
                    table=table_name,
                    column=dim.column_expr,
                    synonyms=safe_syns,
                    hierarchy=list(meta.get("hierarchy") or []),
                    allowGroup=bool(meta.get("allow_group", True)),
                    allowFilter=bool(meta.get("allow_filter", True)),
                    pgTrgmLocal=bool(meta.get("pg_trgm_local", True)),
                    trgmThreshold=float(meta.get("trgm_threshold", 0.35)),
                    noEgressEntity=bool(
                        dim.no_egress
                        or dim.is_sensitive
                        or (ds.no_egress if ds else False)
                        or domain.no_egress
                    ),
                    desc=dim.description,
                    enumValues=enum_items,
                    linkedMetrics=list(meta.get("linked_metrics") or []),
                    owner=str(meta.get("owner") or ""),
                    updatedAt=dim.updated_at.strftime("%Y-%m-%d") if dim.updated_at else "",
                    metadata=dict(meta),
                )
            )

        ui_rules: list[UiBusinessRule] = []
        for r in rules:
            meta = r.metadata_json or {}
            ui_rules.append(
                UiBusinessRule(
                    id=r.code or str(r.id),
                    recordId=str(r.id),
                    name=r.title,
                    type=r.rule_type,
                    domain=domain.name,
                    priority=_priority_label(r.priority),
                    enabled=r.is_active,
                    triggers=list(r.triggers_json or []),
                    desc=r.rule_text,
                    sqlExpr=r.sql_expr or "",
                    owner=str(meta.get("owner") or ""),
                    updatedAt=r.updated_at.strftime("%Y-%m-%d") if r.updated_at else "",
                )
            )

        ui_goldens: list[UiGoldenSqlItem] = []
        for g in goldens:
            ui_goldens.append(
                UiGoldenSqlItem(
                    id=g.code or str(g.id),
                    question=g.question,
                    variants=list(g.variants_json or []),
                    domain=domain.name,
                    domainKey=domain_key,
                    metricCodes=list(g.metric_codes_json or []),
                    source="反馈池晋升" if g.source == "feedback_promoted" else "人工录入",
                    status="已验证" if g.is_verified else "待复核",
                    hits=g.hit_count,
                    verifiedAt=g.updated_at.strftime("%Y-%m-%d") if g.updated_at else "",
                    author=str(g.created_by) if g.created_by else "系统种子",
                    sql=g.sql_text,
                )
            )

        visible_conflict_dims = [
            d
            for d in dims
            if _dimension_cls_level(d, (ctx.scopes or {}).get(d.dataset_id, {})) == "allow"
            and (ctx.scopes or {}).get(d.dataset_id, {}).get("row_mode") == "all_rows"
        ]
        return SemanticWorkspaceResponse(
            domain=DomainResponse.model_validate(domain),
            metrics=ui_metrics,
            dimensions=ui_dims,
            value_conflicts=conflicts(visible_conflict_dims),
            rules=ui_rules,
            goldenSqls=ui_goldens,
        )
