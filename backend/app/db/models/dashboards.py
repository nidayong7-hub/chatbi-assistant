"""Shared semantic references only. Viewer results never enter the metadata database."""

import uuid
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.models.tenant import DEFAULT_TENANT_ID


class Dashboard(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "domain_dashboards"
    __table_args__ = (
        UniqueConstraint("tenant_id", "domain_id", name="uq_domain_dashboards_tenant_domain"),
        CheckConstraint("revision > 0 AND mode IN ('auto','custom')", name="valid_revision"),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    domain_id: Mapped[UUID] = mapped_column(
        ForeignKey("domains.id", ondelete="CASCADE"), index=True
    )
    mode: Mapped[str] = mapped_column(String(12), server_default="auto")
    revision: Mapped[int] = mapped_column(BigInteger, server_default="1")
    default_range_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, server_default='{"kind":"relative","days":30}'
    )
    bindings_json: Mapped[dict[str, Any]] = mapped_column(JSONType, server_default="{}")
    updated_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class DashboardCard(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "domain_dashboard_cards"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "dashboard_id", "position", name="uq_domain_dashboard_cards_tenant_pos"
        ),
        Index("ix_domain_dashboard_cards_tenant_dashboard", "tenant_id", "dashboard_id"),
        CheckConstraint(
            "position BETWEEN 0 AND 15 AND width IN ('half','full') "
            "AND chart_type IN ('kpi','line','bar','pie','table')",
            name="valid_layout",
        ),
        CheckConstraint(
            "(kind='metric' AND metric_id IS NOT NULL) "
            "OR (kind='record_count' AND metric_id IS NULL)",
            name="valid_metric",
        ),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        index=True,
    )
    dashboard_id: Mapped[UUID] = mapped_column(
        ForeignKey("domain_dashboards.id", ondelete="CASCADE")
    )
    dataset_id: Mapped[UUID] = mapped_column(
        ForeignKey("datasets.id", ondelete="RESTRICT"), index=True
    )
    metric_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("metrics.id", ondelete="RESTRICT"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str | None] = mapped_column(String(80))
    chart_type: Mapped[str] = mapped_column(String(8))
    width: Mapped[str] = mapped_column(String(4))
    position: Mapped[int] = mapped_column(SmallInteger)
    options_json: Mapped[dict[str, Any]] = mapped_column(JSONType, server_default="{}")
