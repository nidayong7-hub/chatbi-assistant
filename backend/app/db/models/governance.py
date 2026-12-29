"""ORM models for domain permissions, RLS (row-level), and CLS (column-level) policies."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.models.tenant import DEFAULT_TENANT_ID


class DomainPermission(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "domain_permissions"
    __table_args__ = (
        UniqueConstraint("domain_id", "subject_type", "subject_id", name="domain_subject_unique"),
        Index("ix_domain_permissions_tenant_subject", "tenant_id", "subject_type", "subject_id"),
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
    # "role" or "user"
    subject_type: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    subject_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    # "read" | "manage"
    permission: Mapped[str] = mapped_column(String(32), nullable=False, default="read")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class RLSPolicy(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Row-level security predicate injected into SQL AST by QueryGuardrail."""

    __tablename__ = "rls_policies"
    __table_args__ = (
        Index("ix_rls_policies_tenant_dataset_active", "tenant_id", "dataset_id", "is_active"),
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
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Applies to role/user or all ("all" | "role" | "user")
    subject_type: Mapped[str] = mapped_column(String(16), nullable=False, default="role")
    subject_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    # Parameterized predicate template referencing user.attributes_json keys, e.g.
    # {"column": "region", "op": "in", "attr_key": "regions"}
    predicate_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class CLSPolicy(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Column-level security rule (deny / mask) enforced by QueryGuardrail."""

    __tablename__ = "cls_policies"
    __table_args__ = (
        Index("ix_cls_policies_tenant_dataset_active", "tenant_id", "dataset_id", "is_active"),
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
    column_name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    subject_type: Mapped[str] = mapped_column(String(16), nullable=False, default="role")
    subject_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    # "deny" | "mask_hash" | "mask_partial" | "allow"
    action: Mapped[str] = mapped_column(String(32), nullable=False, default="mask_partial")
    mask_config_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
