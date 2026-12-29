"""ORM models for the lightweight semantic layer."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import (
    Base,
    EmbeddingVector,
    JSONType,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    utc_now,
)
from app.db.models.tenant import DEFAULT_TENANT_ID


class Domain(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "domains"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_domains_tenant_code"),)

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Default LLM egress DLP level for datasets inside this domain: L1 | L2 | L3
    egress_dlp_level: Mapped[str] = mapped_column(String(8), nullable=False, default="L1")
    no_egress: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    datasets: Mapped[list[Dataset]] = relationship(back_populates="domain")


class Dataset(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "datasets"
    __table_args__ = (
        UniqueConstraint("domain_id", "code", name="domain_dataset_code_unique"),
        Index("ix_datasets_tenant_datasource", "tenant_id", "datasource_id"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    domain_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("domains.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    datasource_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasources.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Legacy schema-less registrations bind only to a unique physical table in the datasource.
    source_schema: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_table: Mapped[str] = mapped_column(String(255), nullable=False)
    # Optional controlled SQL view/CTE expression for Track 2 / multi-table joins
    base_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    default_time_column: Mapped[str | None] = mapped_column(String(128), nullable=True)
    allow_track2_sql: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    egress_dlp_level: Mapped[str] = mapped_column(String(8), nullable=False, default="L1")
    no_egress: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    columns_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType,
        nullable=False,
        default=list,
    )
    embedding: Mapped[list[float] | None] = mapped_column(EmbeddingVector(1536), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    domain: Mapped[Domain] = relationship(back_populates="datasets")


class Metric(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "metrics"
    __table_args__ = (
        UniqueConstraint("dataset_id", "code", name="dataset_metric_code_unique"),
        Index("ix_metrics_tenant_status", "tenant_id", "status"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    compute_mode: Mapped[str] = mapped_column(String(12), default="sql", server_default="sql")
    python_config: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    history_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType, default=list, server_default="[]"
    )
    expression_sql: Mapped[str] = mapped_column(Text, nullable=False)
    agg_type: Mapped[str] = mapped_column(String(32), nullable=False, default="custom")
    unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Governance lifecycle: draft | certified | deprecated
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft", index=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="v1.0")
    no_egress: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    synonyms_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    embedding: Mapped[list[float] | None] = mapped_column(EmbeddingVector(1536), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class MetricTrial(Base):
    """Only a server-generated fingerprint is persisted. Never sample rows or results."""

    __tablename__ = "metric_trials"
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("datasets.id", ondelete="CASCADE"), primary_key=True
    )
    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))


class Dimension(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "dimensions"
    __table_args__ = (
        UniqueConstraint("dataset_id", "code", name="dataset_dimension_code_unique"),
        Index("ix_dimensions_tenant_value_mode", "tenant_id", "value_mode"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    column_expr: Mapped[str] = mapped_column(Text, nullable=False)
    data_type: Mapped[str] = mapped_column(String(32), nullable=False, default="string")
    is_time_dimension: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    no_egress: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    enum_values_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    synonyms_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    def __init__(self, **kwargs: Any) -> None:
        # SQLAlchemy column defaults run only on flush. Keep transient definitions safe too.
        kwargs.setdefault("value_mode", "time" if kwargs.get("is_time_dimension") else "enum")
        kwargs["is_time_dimension"] = kwargs["value_mode"] == "time"
        super().__init__(**kwargs)

    value_mode: Mapped[str] = mapped_column(String(16), default="enum", server_default="enum")
    default_time_granularity: Mapped[str | None] = mapped_column(String(12))
    allowed_granularities_json: Mapped[list[str]] = mapped_column(
        JSONType, default=list, server_default="[]"
    )
    multi_match_policy: Mapped[str] = mapped_column(
        String(12), default="contains", server_default="contains"
    )
    ambiguity_policy: Mapped[str] = mapped_column(
        String(20), default="force_clarify", server_default="force_clarify"
    )
    disambiguation_priority: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    sync_source_table: Mapped[str | None] = mapped_column(String(384))
    sync_source_column: Mapped[str | None] = mapped_column(String(128))
    sync_max_values: Mapped[int] = mapped_column(Integer, default=20000, server_default="20000")
    synced_value_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sync_status: Mapped[str] = mapped_column(String(24), default="idle", server_default="idle")
    sync_error: Mapped[str | None] = mapped_column(Text)


class DimensionValueEntry(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "dimension_value_entries"
    __table_args__ = (
        UniqueConstraint("dimension_id", "canonical_value", name="uq_dimension_canonical"),
        Index("ix_dim_val_entries_tenant_dim", "tenant_id", "dimension_id"),
        Index(
            "ix_dimension_values_trgm",
            "normalized_value",
            postgresql_using="gin",
            postgresql_ops={"normalized_value": "gin_trgm_ops"},
        ).ddl_if(dialect="postgresql"),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    dimension_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("dimensions.id", ondelete="CASCADE"))
    canonical_value: Mapped[str] = mapped_column(Text)
    normalized_value: Mapped[str] = mapped_column(Text)
    aliases_json: Mapped[list[str]] = mapped_column(JSONType, default=list, server_default="[]")
    hit_weight: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class BusinessRule(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "business_rules"
    __table_args__ = (
        UniqueConstraint("domain_id", "code", name="domain_rule_code_unique"),
        Index("ix_business_rules_tenant_active", "tenant_id", "is_active"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    domain_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("domains.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    dataset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    code: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    rule_text: Mapped[str] = mapped_column(Text, nullable=False)
    rule_type: Mapped[str] = mapped_column(String(32), nullable=False, default="terminology")
    sql_expr: Mapped[str | None] = mapped_column(Text, nullable=True)
    triggers_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class GoldenSQL(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "golden_sqls"
    __table_args__ = (
        UniqueConstraint("dataset_id", "code", name="dataset_golden_sql_code_unique"),
        Index("ix_golden_sqls_tenant_verified", "tenant_id", "is_verified"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    code: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    dialect: Mapped[str] = mapped_column(String(32), nullable=False, default="postgres")
    sql_text: Mapped[str] = mapped_column(Text, nullable=False)
    spec_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    tags_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    variants_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    metric_codes_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="verified", index=True)
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    embedding: Mapped[list[float] | None] = mapped_column(EmbeddingVector(1536), nullable=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )


class SemanticEmbeddingProfile(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Tracks readiness and stats for an isolated (tenant, model, version, dimension) index."""

    __tablename__ = "semantic_embedding_profiles"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "model_name",
            "model_version",
            "dimension",
            name="uq_semantic_emb_profile",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(48), nullable=False)
    model_name: Mapped[str] = mapped_column(String(160), nullable=False)
    model_version: Mapped[str] = mapped_column(String(64), nullable=False, default="v1")
    dimension: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # empty | building | ready | partial | stale | failed
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="empty", index=True)
    total_assets: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    indexed_assets: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_no_egress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_assets: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class SemanticEmbedding(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Dimension-flexible embedding store isolated by (model_name, model_version, dimension).

    Legacy vector(1536) columns on datasets/metrics/golden_sqls remain untouched for compatibility.
    """

    __tablename__ = "semantic_embeddings"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "entity_type",
            "entity_id",
            "model_name",
            "model_version",
            "dimension",
            name="uq_semantic_emb_entity_profile",
        ),
        Index(
            "ix_semantic_emb_profile_status",
            "model_name",
            "model_version",
            "dimension",
            "status",
            "entity_type",
        ),
        Index(
            "ix_semantic_emb_tenant_profile_status",
            "tenant_id",
            "model_name",
            "model_version",
            "dimension",
            "status",
            "entity_type",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    domain_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("domains.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    dataset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(48), nullable=False)
    model_name: Mapped[str] = mapped_column(String(160), nullable=False)
    model_version: Mapped[str] = mapped_column(String(64), nullable=False, default="v1")
    dimension: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # ready | stale | invalidated | blocked_no_egress | failed
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ready", index=True)
    no_egress: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Untyped pgvector column on PG so 768/1024/1536/2560 coexist with strict profile filtering
    embedding: Mapped[list[float] | None] = mapped_column(EmbeddingVector(None), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TableCatalogEntry(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Unified catalog indexing both modeled datasets and unmodeled physical tables.

    Never auto-creates semantic datasets/metrics/dimensions/rules/golden_sqls for unmodeled tables.
    Inactive semantic datasets are excluded from unmodeled exposure.
    """

    __tablename__ = "table_catalog_entries"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "datasource_id",
            "schema_name",
            "table_name",
            name="uq_table_catalog_ds_schema_table",
        ),
        Index(
            "ix_table_catalog_tenant_ds_active",
            "tenant_id",
            "datasource_id",
            "is_active",
        ),
        Index(
            "ix_table_catalog_datasource_active",
            "datasource_id",
            "is_active",
        ),
        Index(
            "ix_table_catalog_domain_active",
            "domain_id",
            "is_active",
        ),
        Index(
            "ix_table_catalog_modeled_active",
            "is_modeled",
            "is_active",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    datasource_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasources.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    domain_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("domains.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    dataset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasets.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    schema_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default=""
    )
    table_name: Mapped[str] = mapped_column(String(255), nullable=False)
    table_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="table", server_default="table"
    )
    display_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    table_comment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    column_comments_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    business_description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    aliases_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    sample_questions_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    is_modeled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    no_egress: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    sync_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
