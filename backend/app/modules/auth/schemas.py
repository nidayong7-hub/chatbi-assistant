"""Pydantic schemas for authentication endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class LoginRequest(BaseModel):
    """Credentials payload for password login."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=255, description="Username or email address")
    password: str = Field(min_length=1, max_length=256, repr=False)


class ChangePasswordRequest(BaseModel):
    """Self-service password change payload for the currently authenticated user."""

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=256, repr=False)
    new_password: str = Field(min_length=8, max_length=256, repr=False)

    @field_validator("new_password")
    @classmethod
    def _validate_new_password_complexity(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("新密码不能为空或纯空白字符")
        has_letter = any(ch.isalpha() for ch in v)
        has_digit_or_symbol = any(not ch.isalpha() and not ch.isspace() for ch in v)
        if not (has_letter and has_digit_or_symbol):
            raise ValueError("新密码需至少 8 位，且同时包含字母与数字或符号")
        return v


class UserProfile(BaseModel):
    """Public user profile returned by /auth/me and /auth/login (never exposes password hash)."""

    id: uuid.UUID
    tenant_id: uuid.UUID
    tenant_code: str
    tenant_name: str
    tenant_status: str = "active"
    acting_tenant_id: uuid.UUID | None = None
    acting_tenant_code: str | None = None
    acting_tenant_name: str | None = None
    tenant_count: int = 1
    multi_tenant_enabled: bool = False
    is_super_admin: bool = False
    email: str
    username: str
    display_name: str
    is_active: bool
    roles: list[str] = Field(default_factory=list)
    tier: Literal["viewer", "analyst", "admin"] | None = None
    can_export: bool = False
    data_groups: list[str] = Field(default_factory=list)
    data_group_names: list[str] = Field(default_factory=list)
    allowed_domain_ids: list[uuid.UUID] = Field(default_factory=list)
    allowed_domain_codes: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    access_revision: int = 0
    properties: dict[str, list[str]] = Field(default_factory=dict)
    last_login_at: datetime | None = None


class MyColumnProtectionItem(BaseModel):
    """Redacted column-level protection summary visible to the current user."""

    column_name: str
    action: Literal["mask_partial", "deny"]
    label: str


class MyDatasetPermissionSummary(BaseModel):
    """Self-scoped RLS/CLS summary for an authorized dataset (no SQL or policy IDs)."""

    dataset_code: str
    dataset_name: str
    row_scope_status: Literal["unrestricted", "filtered", "restricted_missing_attr"]
    row_scope_summaries: list[str] = Field(default_factory=list)
    has_missing_rls_attr: bool = False
    masked_columns: list[MyColumnProtectionItem] = Field(default_factory=list)
    unclassified_columns: list[str] = Field(default_factory=list)


class MyDomainAccessItem(BaseModel):
    """Authorized domain and its dataset permission summaries for the current user."""

    id: uuid.UUID
    code: str
    name: str
    access: Literal["admin", "manage", "read"]
    datasets: list[MyDatasetPermissionSummary] = Field(default_factory=list)


class MyPermissionsResponse(BaseModel):
    """Read-only self-scoped data permission view returned by GET /api/v1/auth/me/permissions."""

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    tenant_code: str
    tenant_name: str
    tenant_count: int = 1
    multi_tenant_enabled: bool = False
    username: str
    display_name: str
    email: str
    roles: list[str] = Field(default_factory=list)
    tier: Literal["viewer", "analyst", "admin"] | None = None
    can_export: bool = False
    data_groups: list[str] = Field(default_factory=list)
    data_group_names: list[str] = Field(default_factory=list)
    is_admin: bool = False
    is_super_admin: bool = False
    capabilities: list[str] = Field(default_factory=list)
    access_revision: int = 0
    properties: dict[str, list[str]] = Field(default_factory=dict)
    domains: list[MyDomainAccessItem] = Field(default_factory=list)
    summary_warnings: list[str] = Field(default_factory=list)


class TokenResponse(BaseModel):
    """Short-lived access token response. Refresh token is delivered solely via HttpOnly cookie."""

    access_token: str = Field(repr=False)
    token_type: str = "bearer"  # noqa: S105
    expires_in: int
    user: UserProfile


class LogoutResponse(BaseModel):
    """Logout acknowledgement."""

    ok: bool = True
