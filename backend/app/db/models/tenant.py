"""ORM model and canonical constants for SaaS tenants."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Boolean, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, TimestampMixin, UUIDPrimaryKeyMixin

DEFAULT_TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
DEFAULT_TENANT_CODE = "default"
DEFAULT_TENANT_NAME = "默认租户"


class Tenant(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Top-level SaaS isolation boundary owning users, datasources, semantic assets, and audits."""

    __tablename__ = "tenants"

    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # Lifecycle status: "active" | "suspended" | "archived"
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="active",
        server_default="active",
        index=True,
    )
    # Subscription tier: "standard" | "enterprise" | "custom"
    plan: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="standard",
        server_default="standard",
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    # Optional resource limits (e.g. {"max_users": 50, "max_datasources": 10, "max_files": 100})
    quota_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType,
        nullable=False,
        default=dict,
    )
    # Tenant-level defaults (e.g. {"default_egress_dlp_level": "L1"})
    settings_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType,
        nullable=False,
        default=dict,
    )
