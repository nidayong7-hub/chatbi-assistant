"""ORM models for the lightweight semantic layer."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, EmbeddingVector, JSONType, TimestampMixin, UUIDPrimaryKeyMixin


class Domain(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "domains"

    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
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
    __table_args__ = (UniqueConstraint("domain_id", "code", name="domain_dataset_code_unique"),)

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
    __table_args__ = (UniqueConstraint("dataset_id", "code", name="dataset_metric_code_unique"),)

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
    __table_args__ = (UniqueConstraint("dataset_id", "code", name="dataset_dimension_code_unique"),)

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


class BusinessRule(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "business_rules"
    __table_args__ = (UniqueConstraint("domain_id", "code", name="domain_rule_code_unique"),)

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
