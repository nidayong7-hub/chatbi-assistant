"""Per-tenant transactional policy document, with a tenant-scoped append-only change log."""

import uuid
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Index, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, TimestampMixin
from app.db.models.tenant import DEFAULT_TENANT_ID


class AccessState(Base):
    __tablename__ = "access_state"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        primary_key=True,
        default=DEFAULT_TENANT_ID,
    )
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    config: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    __mapper_args__ = {"version_id_col": revision, "version_id_generator": False}


class AccessChange(Base, TimestampMixin):
    __tablename__ = "access_changes"
    __table_args__ = (
        Index("ix_access_changes_tenant_created", "tenant_id", "created_at"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        primary_key=True,
        default=DEFAULT_TENANT_ID,
    )
    revision: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str] = mapped_column(String(255))
