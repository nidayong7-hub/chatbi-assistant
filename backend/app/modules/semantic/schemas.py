"""Pydantic schemas for Semantic Layer governance CRUD, YAML I/O, search, and 4-Tab views."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.python_metrics.config import PythonConfig

DlpLevel = Literal["L1", "L2", "L3"]
MetricStatus = Literal["draft", "certified", "deprecated"]
MetricStatusLabel = Literal["已认证", "草稿", "已废弃"]
RuleType = Literal["default_filter", "metric_policy", "terminology"]
GoldenSqlSource = Literal["manual", "feedback_promoted"]
GoldenSqlStatus = Literal["verified", "pending_review", "draft"]
DimensionUiType = Literal["time", "hierarchy", "enum"]
SearchEntityType = Literal[
    "dataset", "metric", "dimension", "business_rule", "golden_sql", "table_catalog"
]


# ---------------------------------------------------------------------------
# Domain
# ---------------------------------------------------------------------------
class DomainCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    egress_dlp_level: DlpLevel = "L1"
    no_egress: bool = False
    is_active: bool = True


class DomainUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    egress_dlp_level: DlpLevel | None = None
    no_egress: bool | None = None
    is_active: bool | None = None


class DomainResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    description: str
    egress_dlp_level: DlpLevel
    no_egress: bool
    is_active: bool
    owner_id: uuid.UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


# ---------------------------------------------------------------------------
# Dataset
# ---------------------------------------------------------------------------
class DatasetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain_id: uuid.UUID
    datasource_id: uuid.UUID
    code: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    source_schema: str | None = Field(default=None, max_length=128)
    source_table: str = Field(min_length=1, max_length=255)
    base_sql: str | None = None
    default_time_column: str | None = Field(default=None, max_length=128)
    allow_track2_sql: bool = False
    egress_dlp_level: DlpLevel = "L1"
    no_egress: bool = False
    columns_json: list[dict[str, Any]] = Field(default_factory=list)
    is_active: bool = True


class DatasetUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    datasource_id: uuid.UUID | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    source_schema: str | None = Field(default=None, max_length=128)
    source_table: str | None = Field(default=None, min_length=1, max_length=255)
    base_sql: str | None = None
    default_time_column: str | None = Field(default=None, max_length=128)
    allow_track2_sql: bool | None = None
    egress_dlp_level: DlpLevel | None = None
    no_egress: bool | None = None
    columns_json: list[dict[str, Any]] | None = None
    is_active: bool | None = None


class DatasetResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    domain_id: uuid.UUID
    datasource_id: uuid.UUID
    code: str
    name: str
    description: str
    source_schema: str | None = None
    source_table: str
    base_sql: str | None = None
    default_time_column: str | None = None
    allow_track2_sql: bool
    egress_dlp_level: DlpLevel
    no_egress: bool
    columns_json: list[dict[str, Any]] = Field(default_factory=list)
    is_active: bool
    created_at: datetime | None = None
    updated_at: datetime | None = None


# ---------------------------------------------------------------------------
# Metric
# ---------------------------------------------------------------------------
class MetricDefinition(BaseModel):
    compute_mode: Literal["sql", "python"] = "sql"
    python_config: PythonConfig | None = None
    expression_sql: str = Field(default="", max_length=4000)

    @model_validator(mode="after")
    def validate_definition(self) -> MetricDefinition:
        if self.compute_mode == "python":
            if not self.python_config or self.expression_sql.strip():
                raise ValueError("Python 指标需要 python_config 且不能含 SQL 表达式")
        elif not self.expression_sql.strip() or self.python_config is not None:
            raise ValueError("SQL 指标必须提供 SQL 表达式且不能含 Python 脚本")
        return self


class MetricTrialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: uuid.UUID
    code: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
    python_config: PythonConfig
    mode: Literal["mock", "real"]
    group_cols: list[str] = Field(default_factory=list, max_length=12)
    rows: list[dict[str, Any]] = Field(default_factory=list, max_length=1000)


class MetricTrialResult(BaseModel):
    status: Literal["passed"] = "passed"
    duration_ms: int
    input_rows: int
    columns: list[str]
    rows: list[list[Any]]


class MetricCreate(MetricDefinition):
    model_config = ConfigDict(extra="forbid")

    dataset_id: uuid.UUID
    code: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    agg_type: str = Field(default="custom", max_length=32)
    unit: str | None = Field(default=None, max_length=32)
    status: MetricStatus = "draft"
    version: str = Field(default="v1.0", max_length=32)
    no_egress: bool = False
    synonyms_json: list[str] = Field(default_factory=list)
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True


class MetricUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    expression_sql: str | None = Field(default=None, max_length=4000)
    compute_mode: Literal["sql", "python"] | None = None
    python_config: PythonConfig | None = None
    agg_type: str | None = Field(default=None, max_length=32)
    unit: str | None = Field(default=None, max_length=32)
    version: str | None = Field(default=None, max_length=32)
    no_egress: bool | None = None
    synonyms_json: list[str] | None = None
    metadata_json: dict[str, Any] | None = None
    is_active: bool | None = None


class MetricStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: MetricStatus
    version: str | None = Field(default=None, max_length=32)
    change_note: str | None = Field(default=None, max_length=500)
    replaced_by: str | None = Field(default=None, max_length=64)


class MetricResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    dataset_id: uuid.UUID
    code: str
    name: str
    description: str
    compute_mode: Literal["sql", "python"]
    python_config: PythonConfig | None = None
    history_json: list[dict[str, Any]] = Field(default_factory=list)
    expression_sql: str
    agg_type: str
    unit: str | None = None
    status: MetricStatus
    version: str
    no_egress: bool
    synonyms_json: list[str] = Field(default_factory=list)
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    is_active: bool
    created_at: datetime | None = None
    updated_at: datetime | None = None


# ---------------------------------------------------------------------------
# Dimension
# ---------------------------------------------------------------------------
Grain = Literal["hour", "day", "week", "month", "quarter", "year"]


class DimensionOptions(BaseModel):
    value_mode: Literal["time", "enum", "open_entity"] = "enum"
    default_time_granularity: Grain | None = None
    allowed_granularities_json: list[Grain] = Field(default_factory=list)
    multi_match_policy: Literal["contains", "clarify"] = "contains"
    ambiguity_policy: Literal["default_priority", "force_clarify"] = "force_clarify"
    disambiguation_priority: int = Field(0, ge=-2147483648, le=2147483647)
    sync_source_table: str | None = Field(None, max_length=384)
    sync_source_column: str | None = Field(None, max_length=128)
    sync_max_values: int = Field(20000, ge=1, le=20000)


class DimensionMetadata(DimensionOptions):
    synced_value_count: int = Field(0, ge=0)
    last_synced_at: datetime | None = None
    sync_status: str = Field("idle", max_length=24)
    sync_error: str | None = None


class SyncResult(BaseModel):
    sync_status: str
    synced_value_count: int = 0
    last_synced_at: datetime | None = None
    sample: list[str] = Field(default_factory=list)
    truncated: bool = False


class DimensionCreate(DimensionOptions):
    model_config = ConfigDict(extra="forbid")

    dataset_id: uuid.UUID
    code: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    column_expr: str = Field(min_length=1, max_length=1000)
    data_type: str = Field(default="string", max_length=32)
    is_time_dimension: bool = False
    is_sensitive: bool = False
    no_egress: bool = False
    enum_values_json: list[str] = Field(default_factory=list)
    synonyms_json: list[str] = Field(default_factory=list)
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True


class DimensionUpdate(DimensionOptions):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    column_expr: str | None = Field(default=None, min_length=1, max_length=1000)
    data_type: str | None = Field(default=None, max_length=32)
    is_time_dimension: bool | None = None
    is_sensitive: bool | None = None
    no_egress: bool | None = None
    enum_values_json: list[str] | None = None
    synonyms_json: list[str] | None = None
    metadata_json: dict[str, Any] | None = None
    is_active: bool | None = None


class DimensionResponse(DimensionMetadata):
    value_conflicts: list[dict[str, Any]] = Field(default_factory=list)
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    dataset_id: uuid.UUID
    code: str
    name: str
    description: str
    column_expr: str
    data_type: str
    is_time_dimension: bool
    is_sensitive: bool
    no_egress: bool
    enum_values_json: list[str] = Field(default_factory=list)
    synonyms_json: list[str] = Field(default_factory=list)
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    is_active: bool
    created_at: datetime | None = None
    updated_at: datetime | None = None


# ---------------------------------------------------------------------------
# BusinessRule
# ---------------------------------------------------------------------------
class BusinessRuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain_id: uuid.UUID
    dataset_id: uuid.UUID | None = None
    code: str | None = Field(default=None, min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=160)
    rule_text: str = Field(min_length=1, max_length=4000)
    rule_type: RuleType = "terminology"
    sql_expr: str | None = Field(default=None, max_length=4000)
    triggers_json: list[str] = Field(default_factory=list)
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(default=100, ge=0, le=10000)
    is_active: bool = True


class BusinessRuleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: uuid.UUID | None = None
    code: str | None = Field(default=None, min_length=1, max_length=64)
    title: str | None = Field(default=None, min_length=1, max_length=160)
    rule_text: str | None = Field(default=None, min_length=1, max_length=4000)
    rule_type: RuleType | None = None
    sql_expr: str | None = Field(default=None, max_length=4000)
    triggers_json: list[str] | None = None
    metadata_json: dict[str, Any] | None = None
    priority: int | None = Field(default=None, ge=0, le=10000)
    is_active: bool | None = None


class BusinessRuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    domain_id: uuid.UUID
    dataset_id: uuid.UUID | None = None
    code: str | None = None
    title: str
    rule_text: str
    rule_type: str
    sql_expr: str | None = None
    triggers_json: list[str] = Field(default_factory=list)
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    priority: int
    is_active: bool
    created_at: datetime | None = None
    updated_at: datetime | None = None


# ---------------------------------------------------------------------------
# GoldenSQL
# ---------------------------------------------------------------------------
class GoldenSQLCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: uuid.UUID
    code: str | None = Field(default=None, min_length=1, max_length=64)
    question: str = Field(min_length=1, max_length=2000)
    dialect: str = Field(default="postgres", min_length=1, max_length=32)
    sql_text: str = Field(min_length=1, max_length=20000)
    spec_json: dict[str, Any] | None = None
    tags_json: list[str] = Field(default_factory=list)
    variants_json: list[str] = Field(default_factory=list)
    metric_codes_json: list[str] = Field(default_factory=list)
    source: GoldenSqlSource = "manual"
    status: GoldenSqlStatus = "pending_review"
    is_verified: bool = False


class GoldenSQLUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(default=None, min_length=1, max_length=64)
    question: str | None = Field(default=None, min_length=1, max_length=2000)
    dialect: str | None = Field(default=None, min_length=1, max_length=32)
    sql_text: str | None = Field(default=None, min_length=1, max_length=20000)
    spec_json: dict[str, Any] | None = None
    tags_json: list[str] | None = None
    variants_json: list[str] | None = None
    metric_codes_json: list[str] | None = None
    source: GoldenSqlSource | None = None


class GoldenSQLVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_verified: bool = True
    status: GoldenSqlStatus | None = None


class GoldenSQLResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    dataset_id: uuid.UUID
    code: str | None = None
    question: str
    dialect: str
    sql_text: str
    spec_json: dict[str, Any] | None = None
    tags_json: list[str] = Field(default_factory=list)
    variants_json: list[str] = Field(default_factory=list)
    metric_codes_json: list[str] = Field(default_factory=list)
    source: str
    status: str
    hit_count: int
    is_verified: bool
    created_by: uuid.UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class DeleteResponse(BaseModel):
    ok: bool = True
    id: uuid.UUID


# ---------------------------------------------------------------------------
# Declarative YAML Import / Export schemas
# ---------------------------------------------------------------------------
class YamlMetricItem(MetricDefinition):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    agg_type: str = "custom"
    unit: str | None = None
    status: MetricStatus = "draft"
    version: str = "v1.0"
    no_egress: bool = False
    synonyms: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True


class YamlDimensionItem(DimensionMetadata):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    column_expr: str = Field(min_length=1)
    data_type: str = "string"
    is_time_dimension: bool = False
    is_sensitive: bool = False
    no_egress: bool = False
    enum_values: list[str] = Field(default_factory=list)
    synonyms: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True


class YamlGoldenSqlItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(default=None, min_length=1, max_length=64)
    question: str = Field(min_length=1)
    dialect: str = "postgres"
    sql_text: str = Field(min_length=1)
    spec: dict[str, Any] | None = None
    tags: list[str] = Field(default_factory=list)
    variants: list[str] = Field(default_factory=list)
    metric_codes: list[str] = Field(default_factory=list)
    source: GoldenSqlSource = "manual"
    status: GoldenSqlStatus = "verified"
    is_verified: bool = True


class YamlBusinessRuleItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(default=None, min_length=1, max_length=64)
    dataset_code: str | None = None
    title: str = Field(min_length=1, max_length=160)
    rule_text: str = Field(min_length=1)
    rule_type: RuleType = "terminology"
    sql_expr: str | None = None
    triggers: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(default=100, ge=0, le=10000)
    is_active: bool = True


class YamlDatasetItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    datasource_name: str | None = None
    datasource_id: uuid.UUID | None = None
    source_schema: str | None = None
    source_table: str = Field(min_length=1, max_length=255)
    base_sql: str | None = None
    default_time_column: str | None = None
    allow_track2_sql: bool = False
    egress_dlp_level: DlpLevel = "L1"
    no_egress: bool = False
    columns: list[dict[str, Any]] = Field(default_factory=list)
    is_active: bool = True
    metrics: list[YamlMetricItem] = Field(default_factory=list)
    dimensions: list[YamlDimensionItem] = Field(default_factory=list)
    golden_sqls: list[YamlGoldenSqlItem] = Field(default_factory=list)


class YamlDomainBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    egress_dlp_level: DlpLevel = "L1"
    no_egress: bool = False
    is_active: bool = True


class SemanticYamlBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(default="1.0", max_length=16)
    domain: YamlDomainBlock
    datasets: list[YamlDatasetItem] = Field(default_factory=list)
    business_rules: list[YamlBusinessRuleItem] = Field(default_factory=list)


class YamlImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    yaml_content: str = Field(min_length=1, max_length=2_000_000)
    default_datasource_id: uuid.UUID | None = None
    dry_run: bool = False


class YamlImportSummary(BaseModel):
    domain_code: str
    domain_id: uuid.UUID | None = None
    dry_run: bool = False
    created: dict[str, int] = Field(default_factory=dict)
    updated: dict[str, int] = Field(default_factory=dict)
    unchanged: dict[str, int] = Field(default_factory=dict)


class YamlExportJsonResponse(BaseModel):
    domain_code: str
    yaml_content: str
    counts: dict[str, int]


# ---------------------------------------------------------------------------
# Hybrid Semantic Retrieval
# ---------------------------------------------------------------------------
class SemanticSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=500)
    domain_id: uuid.UUID | None = None
    dataset_id: uuid.UUID | None = None
    entity_types: list[SearchEntityType] | None = None
    top_k: int = Field(default=10, ge=1, le=50)
    query_embedding: list[float] | None = None
    include_unverified: bool = False


class SemanticSearchHit(BaseModel):
    entity_type: SearchEntityType
    id: uuid.UUID
    domain_id: uuid.UUID | None = None
    dataset_id: uuid.UUID | None = None
    code: str | None = None
    name: str
    score: float
    match_source: str
    snippet: str
    no_egress: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class RetrievalChannelDiagnostic(BaseModel):
    """Per-channel observability metadata (NEVER contains raw vectors or API keys)."""

    channel: Literal["keyword", "fuzzy", "vector"]
    engine: str
    invoked: bool = False
    status: Literal["ok", "skipped", "fallback", "error"] = "skipped"
    latency_ms: int = 0
    hit_count: int = 0
    error_code: str | None = None
    reason: str | None = None
    model_name: str | None = None
    model_version: str | None = None
    dimension: int | None = None
    index_coverage: float | None = None
    indexed_count: int | None = None
    eligible_count: int | None = None
    matches: list[dict[str, Any]] = Field(default_factory=list)


class SemanticSearchResponse(BaseModel):
    query: str
    backend: str
    hits: list[SemanticSearchHit]
    total: int
    vector_status: Literal["used", "fallback_text", "skipped", "legacy_param"] = "skipped"
    degradation_reason: str | None = None
    degradation_message: str | None = None
    vector_profile: dict[str, Any] | None = None
    channels: list[RetrievalChannelDiagnostic] = Field(default_factory=list)
    fusion_summary: dict[str, Any] = Field(default_factory=dict)
    filter_stats: dict[str, int] = Field(default_factory=dict)
    two_stage_retrieval: dict[str, Any] | None = None


class TableCatalogEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    datasource_id: uuid.UUID
    domain_id: uuid.UUID | None = None
    dataset_id: uuid.UUID | None = None
    schema_name: str
    table_name: str
    table_type: str
    display_name: str
    table_comment: str
    column_comments_json: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("column_comments_json")
    @classmethod
    def public_columns(cls, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            c
            for c in value
            if c.get("name")
            and "_physical_columns" not in c
            and "_manual_no_egress" not in c
            and "_inherited_no_egress" not in c
        ]

    business_description: str = ""
    aliases_json: list[str] = Field(default_factory=list)
    sample_questions_json: list[str] = Field(default_factory=list)
    is_modeled: bool
    is_active: bool
    no_egress: bool
    sync_hash: str
    last_synced_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


# ---------------------------------------------------------------------------
# Frontend 4-Tab Contract-Aligned Projections (frontend/src/types/contracts.ts)
# ---------------------------------------------------------------------------
class UiMetricConfusedRef(BaseModel):
    targetCode: str  # noqa: N815
    targetName: str  # noqa: N815
    diff: str


class UiMetricSamplePoint(BaseModel):
    name: str
    val: float
    target: float


class UiGoldenSqlRef(BaseModel):
    q: str
    sql: str


class UiSemanticMetric(BaseModel):
    recordId: str
    datasetId: str
    compute_mode: str
    python_config: PythonConfig | None = None
    code: str
    aliases: list[str] = Field(default_factory=list)
    name: str
    domain: str
    domainKey: str  # noqa: N815
    status: MetricStatusLabel
    version: str
    noEgress: bool  # noqa: N815
    unit: str
    table: str
    timeField: str  # noqa: N815
    timeDesc: str  # noqa: N815
    synonyms: list[str] = Field(default_factory=list)
    bizDef: str  # noqa: N815
    formula: str
    expr: str
    defaultFilter: str  # noqa: N815
    dims: list[str] = Field(default_factory=list)
    owner: str
    team: str
    updatedAt: str  # noqa: N815
    changeNote: str  # noqa: N815
    replacedBy: str | None = None  # noqa: N815
    confusedWith: list[UiMetricConfusedRef] = Field(default_factory=list)  # noqa: N815
    goldenSqls: list[UiGoldenSqlRef] = Field(default_factory=list)  # noqa: N815
    sampleSeries: list[UiMetricSamplePoint] = Field(default_factory=list)  # noqa: N815


class UiDimensionEnumItem(BaseModel):
    code: str
    label: str
    alias: str = ""
    note: str = ""


class UiSemanticDimension(DimensionMetadata):
    dataset_id: uuid.UUID
    is_sensitive: bool
    no_egress: bool
    recordId: str | None = None  # noqa: N815
    code: str
    name: str
    domain: str
    type: DimensionUiType
    table: str
    column: str
    synonyms: list[str] = Field(default_factory=list)
    hierarchy: list[str] = Field(default_factory=list)
    allowGroup: bool = True  # noqa: N815
    allowFilter: bool = True  # noqa: N815
    pgTrgmLocal: bool = True  # noqa: N815
    trgmThreshold: float = 0.35  # noqa: N815
    noEgressEntity: bool = False  # noqa: N815
    desc: str = ""
    enumValues: list[UiDimensionEnumItem] = Field(default_factory=list)  # noqa: N815
    linkedMetrics: list[str] = Field(default_factory=list)  # noqa: N815
    owner: str = ""
    updatedAt: str = ""  # noqa: N815
    metadata: dict[str, Any] = Field(default_factory=dict)


class UiBusinessRule(BaseModel):
    id: str
    recordId: str | None = None  # noqa: N815
    name: str
    type: RuleType
    domain: str
    priority: Literal["P0 强制", "P1 高", "P2 中"]
    enabled: bool
    triggers: list[str] = Field(default_factory=list)
    desc: str
    sqlExpr: str  # noqa: N815
    owner: str
    updatedAt: str  # noqa: N815


class UiGoldenSqlItem(BaseModel):
    id: str
    question: str
    variants: list[str] = Field(default_factory=list)
    domain: str
    domainKey: str  # noqa: N815
    metricCodes: list[str] = Field(default_factory=list)  # noqa: N815
    source: Literal["人工录入", "反馈池晋升"]
    status: Literal["已验证", "待复核"]
    hits: int
    verifiedAt: str  # noqa: N815
    author: str
    sql: str


class SemanticWorkspaceResponse(BaseModel):
    """4-Tab semantic layer payload strictly matching frontend/src/types/contracts.ts."""

    domain: DomainResponse
    metrics: list[UiSemanticMetric] = Field(default_factory=list)
    value_conflicts: list[dict[str, Any]] = Field(default_factory=list)
    dimensions: list[UiSemanticDimension] = Field(default_factory=list)
    rules: list[UiBusinessRule] = Field(default_factory=list)
    goldenSqls: list[UiGoldenSqlItem] = Field(default_factory=list)  # noqa: N815
