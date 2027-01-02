"""FastAPI HTTP router for /api/v1/semantic governance APIs."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import ServiceUnavailableError
from app.db.session import get_db_session
from app.modules.auth.dependencies import get_current_user_context, require_operation
from app.modules.datasources.resolver import ConnectorResolver, get_connector_resolver
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.semantic.catalog import (
    TableCatalogDescriptionImportRequest,
    import_table_catalog_descriptions,
    list_table_catalog_entries,
    sync_table_catalog,
)
from app.modules.semantic.embeddings import (
    SemanticEmbeddingIndexer,
    SyncMode,
    get_embedding_index_status,
    invalidate_entity_embeddings,
    list_embedding_entries,
    resolve_embedding_provider,
)
from app.modules.semantic.repository import SemanticRepository
from app.modules.semantic.schemas import (
    BusinessRuleCreate,
    BusinessRuleResponse,
    BusinessRuleUpdate,
    DatasetCreate,
    DatasetResponse,
    DatasetUpdate,
    DeleteResponse,
    DimensionCreate,
    DimensionResponse,
    DimensionUpdate,
    DomainCreate,
    DomainResponse,
    DomainUpdate,
    GoldenSQLCreate,
    GoldenSQLResponse,
    GoldenSQLUpdate,
    GoldenSQLVerifyRequest,
    MetricCreate,
    MetricResponse,
    MetricStatusUpdate,
    MetricTrialRequest,
    MetricTrialResult,
    MetricUpdate,
    SemanticSearchRequest,
    SemanticSearchResponse,
    SemanticWorkspaceResponse,
    SyncResult,
    TableCatalogEntryResponse,
    YamlExportJsonResponse,
    YamlImportRequest,
    YamlImportSummary,
)
from app.modules.semantic.seed import seed_sales_demo_pack
from app.modules.semantic.service import SemanticService
from app.modules.semantic.sync import sync_values
from app.modules.semantic.trials import trial

router = APIRouter(prefix="/semantic", tags=["semantic"])


class SeedDemoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    datasource_id: uuid.UUID | None = None


class EmbeddingSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: SyncMode = "incremental"
    domain_id: uuid.UUID | None = None
    dry_run: bool = False
    deactivate_other_profiles: bool = False


class EmbeddingInvalidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_type: Literal[
        "dataset", "metric", "dimension", "business_rule", "golden_sql", "table_catalog"
    ]
    entity_id: uuid.UUID
    delete_rows: bool = False


class TableCatalogSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    datasource_id: uuid.UUID | None = None
    dry_run: bool = False
    deactivate_missing: bool = True


def get_semantic_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> SemanticService:
    return SemanticService(SemanticRepository(session), settings=settings)


# ---------------------------------------------------------------------------
# Domains
# ---------------------------------------------------------------------------
@router.get("/domains", response_model=list[DomainResponse])
async def list_domains(
    active_only: bool = Query(default=False),
    ctx: UserSecurityContext = Depends(get_current_user_context),
    service: SemanticService = Depends(get_semantic_service),
) -> list[DomainResponse]:
    rows = await service.list_domains(ctx, active_only=active_only)
    return [DomainResponse.model_validate(r) for r in rows]


@router.post("/domains", response_model=DomainResponse, status_code=status.HTTP_201_CREATED)
async def create_domain(
    payload: DomainCreate,
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> DomainResponse:
    row = await service.create_domain(payload, ctx)
    return DomainResponse.model_validate(row)


@router.get("/domains/{domain_id}", response_model=DomainResponse)
async def get_domain(
    domain_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> DomainResponse:
    return DomainResponse.model_validate(await service.get_domain(domain_id, ctx))


@router.patch("/domains/{domain_id}", response_model=DomainResponse)
async def update_domain(
    domain_id: uuid.UUID,
    payload: DomainUpdate,
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> DomainResponse:
    return DomainResponse.model_validate(await service.update_domain(domain_id, payload, ctx))


@router.delete("/domains/{domain_id}", response_model=DeleteResponse)
async def delete_domain(
    domain_id: uuid.UUID,
    force: bool = Query(default=False),
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> DeleteResponse:
    await service.delete_domain(domain_id, ctx, force=force)
    return DeleteResponse(id=domain_id)


# ---------------------------------------------------------------------------
# Datasets
# ---------------------------------------------------------------------------
def public_dataset(row: DatasetResponse, ctx: UserSecurityContext) -> DatasetResponse:
    scope = (ctx.scopes or {}).get(row.id, {})
    if not scope:
        return row
    col_levels = scope.get("columns") or {}
    public = []
    for field in row.columns_json:
        name = field.get("name")
        if not name or col_levels.get(name, "deny") == "deny":
            continue
        public.append({k: v for k, v in field.items() if k in {"name", "type", "role"}})
    row.columns_json = public
    row.base_sql = None
    if row.default_time_column not in {c["name"] for c in public}:
        row.default_time_column = None
    return row


@router.get("/datasets", response_model=list[DatasetResponse])
async def list_datasets(
    domain_id: uuid.UUID | None = Query(default=None),
    datasource_id: uuid.UUID | None = Query(default=None),
    active_only: bool = Query(default=False),
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> list[DatasetResponse]:
    rows = await service.list_datasets(
        ctx, domain_id=domain_id, datasource_id=datasource_id, active_only=active_only
    )
    return [public_dataset(DatasetResponse.model_validate(r), ctx) for r in rows]


@router.post("/datasets", response_model=DatasetResponse, status_code=status.HTTP_201_CREATED)
async def create_dataset(
    payload: DatasetCreate,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> DatasetResponse:
    return DatasetResponse.model_validate(await service.create_dataset(payload, ctx))


@router.get("/datasets/{dataset_id}", response_model=DatasetResponse)
async def get_dataset(
    dataset_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> DatasetResponse:
    return public_dataset(
        DatasetResponse.model_validate(await service.get_dataset(dataset_id, ctx)), ctx
    )


@router.patch("/datasets/{dataset_id}", response_model=DatasetResponse)
async def update_dataset(
    dataset_id: uuid.UUID,
    payload: DatasetUpdate,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> DatasetResponse:
    return DatasetResponse.model_validate(await service.update_dataset(dataset_id, payload, ctx))


@router.delete("/datasets/{dataset_id}", response_model=DeleteResponse)
async def delete_dataset(
    dataset_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> DeleteResponse:
    await service.delete_dataset(dataset_id, ctx)
    return DeleteResponse(id=dataset_id)


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
@router.get("/metrics", response_model=list[MetricResponse])
async def list_metrics(
    domain_id: uuid.UUID | None = Query(default=None),
    dataset_id: uuid.UUID | None = Query(default=None),
    metric_status: str | None = Query(default=None, alias="status"),
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> list[MetricResponse]:
    rows = await service.list_metrics(
        ctx, domain_id=domain_id, dataset_id=dataset_id, status=metric_status
    )
    return [MetricResponse.model_validate(r) for r in rows]


@router.post("/metrics/trial", response_model=MetricTrialResult)
async def trial_metric(
    payload: MetricTrialRequest,
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    session: AsyncSession = Depends(get_db_session),
    resolver: ConnectorResolver = Depends(get_connector_resolver),
) -> MetricTrialResult:
    ctx.require("chat:ask")
    return await trial(payload, ctx, session, resolver)


@router.post("/metrics", response_model=MetricResponse, status_code=status.HTTP_201_CREATED)
async def create_metric(
    payload: MetricCreate,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> MetricResponse:
    return MetricResponse.model_validate(await service.create_metric(payload, ctx))


@router.get("/metrics/{metric_id}", response_model=MetricResponse)
async def get_metric(
    metric_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> MetricResponse:
    return MetricResponse.model_validate(await service.get_metric(metric_id, ctx))


@router.patch("/metrics/{metric_id}", response_model=MetricResponse)
async def update_metric(
    metric_id: uuid.UUID,
    payload: MetricUpdate,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> MetricResponse:
    return MetricResponse.model_validate(await service.update_metric(metric_id, payload, ctx))


@router.post("/metrics/{metric_id}/status", response_model=MetricResponse)
async def update_metric_status(
    metric_id: uuid.UUID,
    payload: MetricStatusUpdate,
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> MetricResponse:
    return MetricResponse.model_validate(
        await service.update_metric_status(metric_id, payload, ctx)
    )


@router.delete("/metrics/{metric_id}", response_model=DeleteResponse)
async def delete_metric(
    metric_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> DeleteResponse:
    await service.delete_metric(metric_id, ctx)
    return DeleteResponse(id=metric_id)


# ---------------------------------------------------------------------------
# Dimensions
# ---------------------------------------------------------------------------
@router.get("/dimensions", response_model=list[DimensionResponse])
async def list_dimensions(
    domain_id: uuid.UUID | None = Query(default=None),
    dataset_id: uuid.UUID | None = Query(default=None),
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> list[DimensionResponse]:
    rows = await service.list_dimensions(ctx, domain_id=domain_id, dataset_id=dataset_id)
    return [DimensionResponse.model_validate(r) for r in rows]


@router.post("/dimensions", response_model=DimensionResponse, status_code=status.HTTP_201_CREATED)
async def create_dimension(
    payload: DimensionCreate,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> DimensionResponse:
    return await service.dimension_response(await service.create_dimension(payload, ctx), ctx)


@router.post("/dimensions/{dimension_id}/sync-values")
async def sync_dimension_values(
    dimension_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    session: AsyncSession = Depends(get_db_session),
    resolver: ConnectorResolver = Depends(get_connector_resolver),
) -> SyncResult:
    return await sync_values(session, dimension_id, ctx, resolver)


@router.get("/dimensions/{dimension_id}", response_model=DimensionResponse)
async def get_dimension(
    dimension_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> DimensionResponse:
    return DimensionResponse.model_validate(await service.get_dimension(dimension_id, ctx))


@router.patch("/dimensions/{dimension_id}", response_model=DimensionResponse)
async def update_dimension(
    dimension_id: uuid.UUID,
    payload: DimensionUpdate,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> DimensionResponse:
    return await service.dimension_response(
        await service.update_dimension(dimension_id, payload, ctx), ctx
    )


@router.delete("/dimensions/{dimension_id}", response_model=DeleteResponse)
async def delete_dimension(
    dimension_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> DeleteResponse:
    await service.delete_dimension(dimension_id, ctx)
    return DeleteResponse(id=dimension_id)


# ---------------------------------------------------------------------------
# BusinessRules
# ---------------------------------------------------------------------------
@router.get("/rules", response_model=list[BusinessRuleResponse])
async def list_rules(
    domain_id: uuid.UUID | None = Query(default=None),
    dataset_id: uuid.UUID | None = Query(default=None),
    rule_type: str | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> list[BusinessRuleResponse]:
    rows = await service.list_rules(
        ctx,
        domain_id=domain_id,
        dataset_id=dataset_id,
        rule_type=rule_type,
        is_active=is_active,
    )
    return [BusinessRuleResponse.model_validate(r) for r in rows]


@router.post("/rules", response_model=BusinessRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_rule(
    payload: BusinessRuleCreate,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> BusinessRuleResponse:
    return BusinessRuleResponse.model_validate(await service.create_rule(payload, ctx))


@router.get("/rules/{rule_id}", response_model=BusinessRuleResponse)
async def get_rule(
    rule_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> BusinessRuleResponse:
    return BusinessRuleResponse.model_validate(await service.get_rule(rule_id, ctx))


@router.patch("/rules/{rule_id}", response_model=BusinessRuleResponse)
async def update_rule(
    rule_id: uuid.UUID,
    payload: BusinessRuleUpdate,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> BusinessRuleResponse:
    return BusinessRuleResponse.model_validate(await service.update_rule(rule_id, payload, ctx))


@router.delete("/rules/{rule_id}", response_model=DeleteResponse)
async def delete_rule(
    rule_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> DeleteResponse:
    await service.delete_rule(rule_id, ctx)
    return DeleteResponse(id=rule_id)


# ---------------------------------------------------------------------------
# GoldenSQLs
# ---------------------------------------------------------------------------
@router.get("/golden-sqls", response_model=list[GoldenSQLResponse])
async def list_golden_sqls(
    domain_id: uuid.UUID | None = Query(default=None),
    dataset_id: uuid.UUID | None = Query(default=None),
    sql_status: str | None = Query(default=None, alias="status"),
    is_verified: bool | None = Query(default=None),
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> list[GoldenSQLResponse]:
    rows = await service.list_golden_sqls(
        ctx,
        domain_id=domain_id,
        dataset_id=dataset_id,
        status=sql_status,
        is_verified=is_verified,
    )
    return [GoldenSQLResponse.model_validate(r) for r in rows]


@router.post("/golden-sqls", response_model=GoldenSQLResponse, status_code=status.HTTP_201_CREATED)
async def create_golden_sql(
    payload: GoldenSQLCreate,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> GoldenSQLResponse:
    return GoldenSQLResponse.model_validate(await service.create_golden_sql(payload, ctx))


@router.get("/golden-sqls/{golden_sql_id}", response_model=GoldenSQLResponse)
async def get_golden_sql(
    golden_sql_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> GoldenSQLResponse:
    return GoldenSQLResponse.model_validate(await service.get_golden_sql(golden_sql_id, ctx))


@router.patch("/golden-sqls/{golden_sql_id}", response_model=GoldenSQLResponse)
async def update_golden_sql(
    golden_sql_id: uuid.UUID,
    payload: GoldenSQLUpdate,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> GoldenSQLResponse:
    return GoldenSQLResponse.model_validate(
        await service.update_golden_sql(golden_sql_id, payload, ctx)
    )


@router.post("/golden-sqls/{golden_sql_id}/verify", response_model=GoldenSQLResponse)
async def verify_golden_sql(
    golden_sql_id: uuid.UUID,
    payload: GoldenSQLVerifyRequest,
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> GoldenSQLResponse:
    return GoldenSQLResponse.model_validate(
        await service.verify_golden_sql(golden_sql_id, payload, ctx)
    )


@router.delete("/golden-sqls/{golden_sql_id}", response_model=DeleteResponse)
async def delete_golden_sql(
    golden_sql_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("semantic:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> DeleteResponse:
    await service.delete_golden_sql(golden_sql_id, ctx)
    return DeleteResponse(id=golden_sql_id)


# ---------------------------------------------------------------------------
# YAML Import / Export, Search, Workspace (4-Tab), Demo Seed
# ---------------------------------------------------------------------------
@router.post("/yaml/import", response_model=YamlImportSummary)
async def import_semantic_yaml(
    payload: YamlImportRequest,
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    service: SemanticService = Depends(get_semantic_service),
) -> YamlImportSummary:
    return await service.import_yaml(payload, ctx)


@router.get("/yaml/export", response_model=None)
async def export_semantic_yaml(
    domain_code: str = Query(min_length=1, max_length=64),
    output_format: Literal["yaml", "json"] = Query(default="yaml", alias="format"),
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> Response | YamlExportJsonResponse:
    yaml_text, counts = await service.export_yaml(domain_code, ctx)
    if output_format == "json":
        return YamlExportJsonResponse(
            domain_code=domain_code, yaml_content=yaml_text, counts=counts
        )
    return Response(
        content=yaml_text,
        media_type="application/x-yaml",
        headers={"Content-Disposition": f'attachment; filename="{domain_code}-semantic.yaml"'},
    )


@router.post("/search", response_model=SemanticSearchResponse)
async def search_semantic(
    payload: SemanticSearchRequest,
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> SemanticSearchResponse:
    return await service.search(payload, ctx)


@router.get("/workspace/{domain_code}", response_model=SemanticWorkspaceResponse)
async def get_semantic_workspace(
    domain_code: str,
    ctx: UserSecurityContext = Depends(require_operation("semantic:read")),
    service: SemanticService = Depends(get_semantic_service),
) -> SemanticWorkspaceResponse:
    return await service.get_workspace(domain_code, ctx)


@router.post("/seed/sales-demo", response_model=YamlImportSummary)
async def trigger_sales_demo_seed(
    payload: SeedDemoRequest | None = None,
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> YamlImportSummary:
    return await seed_sales_demo_pack(
        session,
        tenant_id=ctx.effective_tenant_id,
        owner_id=ctx.user_id,
        datasource_id=payload.datasource_id if payload else None,
    )


# ---------------------------------------------------------------------------
# Semantic Embedding Index Governance (local-first; zero keys/vectors exposed)
# ---------------------------------------------------------------------------
@router.get("/embeddings/status")
async def get_embeddings_status(
    domain_id: uuid.UUID | None = Query(default=None),
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    return await get_embedding_index_status(
        session, settings, tenant_id=ctx.effective_tenant_id, domain_id=domain_id
    )


@router.get("/embeddings/entries")
async def list_embeddings_entries(
    domain_id: uuid.UUID | None = Query(default=None),
    entity_type: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    profile_scope: Literal["active", "all"] = Query(default="active"),
    include_unindexed: bool = Query(default=True),
    search: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    return await list_embedding_entries(
        session,
        settings,
        tenant_id=ctx.effective_tenant_id,
        domain_id=domain_id,
        entity_type=entity_type,
        status=status_filter,
        profile_scope=profile_scope,
        include_unindexed=include_unindexed,
        search=search,
        limit=limit,
        offset=offset,
    )


@router.post("/embeddings/sync")
async def sync_embeddings_index(
    payload: EmbeddingSyncRequest,
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    _profile, provider, err_code, err_reason = resolve_embedding_provider(settings)
    if provider is None:
        raise ServiceUnavailableError(
            err_reason or "Embedding 服务未就绪",
            code=err_code or "EMBEDDING_NOT_CONFIGURED",
        )
    indexer = SemanticEmbeddingIndexer(session=session, provider=provider)
    report = await indexer.sync(
        mode=payload.mode,
        tenant_id=ctx.effective_tenant_id,
        domain_id=payload.domain_id,
        dry_run=payload.dry_run,
        deactivate_other_profiles=payload.deactivate_other_profiles,
    )
    return report.to_dict()


@router.post("/embeddings/invalidate")
async def invalidate_embeddings_entry(
    payload: EmbeddingInvalidateRequest,
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    count = await invalidate_entity_embeddings(
        session,
        entity_type=payload.entity_type,
        entity_id=payload.entity_id,
        tenant_id=ctx.effective_tenant_id,
        delete_rows=payload.delete_rows,
    )
    await session.commit()
    return {"ok": True, "affected": count}


# ---------------------------------------------------------------------------
# Unified Table Catalog Governance (Admin API; manual sync & explicit import)
# ---------------------------------------------------------------------------
@router.get("/table-catalog", response_model=list[TableCatalogEntryResponse])
async def get_table_catalog(
    datasource_id: uuid.UUID | None = Query(default=None),
    domain_id: uuid.UUID | None = Query(default=None),
    is_modeled: bool | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> list[TableCatalogEntryResponse]:
    rows = await list_table_catalog_entries(
        session,
        tenant_id=ctx.effective_tenant_id,
        datasource_id=datasource_id,
        domain_id=domain_id,
        is_modeled=is_modeled,
        is_active=is_active,
    )
    return [TableCatalogEntryResponse.model_validate(r) for r in rows]


@router.post("/table-catalog/sync")
async def trigger_table_catalog_sync(
    payload: TableCatalogSyncRequest,
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    session: AsyncSession = Depends(get_db_session),
    connector_resolver: ConnectorResolver = Depends(get_connector_resolver),
) -> dict[str, Any]:
    report = await sync_table_catalog(
        session,
        connector_resolver=connector_resolver,
        tenant_id=ctx.effective_tenant_id,
        datasource_id=payload.datasource_id,
        dry_run=payload.dry_run,
        deactivate_missing=payload.deactivate_missing,
    )
    return report.to_dict()


@router.post("/table-catalog/descriptions/import")
async def import_catalog_descriptions(
    payload: TableCatalogDescriptionImportRequest,
    ctx: UserSecurityContext = Depends(require_operation("governance:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    return await import_table_catalog_descriptions(
        session, payload, tenant_id=ctx.effective_tenant_id
    )
