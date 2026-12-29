"""Pydantic schemas for /api/v1/platform/tenants endpoints."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TENANT_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
USERNAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{1,63}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

TenantStatus = Literal["active", "suspended", "archived"]
TenantPlan = Literal["standard", "enterprise", "custom"]

ALLOWED_QUOTA_KEYS = frozenset({"max_users", "max_datasources", "max_files"})


def _validate_quota_json(value: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for k, v in value.items():
        key = str(k).strip()
        if key not in ALLOWED_QUOTA_KEYS:
            raise ValueError(
                f"Unsupported quota key '{key}'; allowed: {sorted(ALLOWED_QUOTA_KEYS)}"
            )
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, int) or v < 1 or v > 100000:
            raise ValueError(f"Quota '{key}' must be an integer between 1 and 100000")
        cleaned[key] = v
    return cleaned


class InitialAdminPayload(BaseModel):
    """Initial tenant administrator created atomically with a new tenant."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=2, max_length=64)
    email: str = Field(min_length=5, max_length=255)
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=256, repr=False)

    @field_validator("username")
    @classmethod
    def _check_username(cls, v: str) -> str:
        s = v.strip()
        if not USERNAME_RE.match(s):
            raise ValueError("Username must be 2-64 chars: letters, digits, _, ., -")
        return s

    @field_validator("email")
    @classmethod
    def _check_email(cls, v: str) -> str:
        s = v.strip().lower()
        if not EMAIL_RE.match(s):
            raise ValueError("Invalid email address format")
        return s

    @field_validator("password")
    @classmethod
    def _check_password(cls, v: str) -> str:
        has_letter = any(ch.isalpha() for ch in v)
        has_digit_or_sym = any(not ch.isalpha() and not ch.isspace() for ch in v)
        if not (has_letter and has_digit_or_sym):
            raise ValueError("Password must be at least 8 chars with letters and digits/symbols")
        return v


class TenantCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=2, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    plan: TenantPlan = "standard"
    quota_json: dict[str, Any] = Field(default_factory=dict)
    settings_json: dict[str, Any] = Field(default_factory=dict)
    initial_admin: InitialAdminPayload

    @field_validator("code")
    @classmethod
    def _check_code(cls, v: str) -> str:
        s = v.strip().lower()
        if not TENANT_CODE_RE.match(s):
            raise ValueError("Tenant code must be 2-64 lowercase chars: a-z, 0-9, _, -")
        return s

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Tenant name must not be empty")
        return s

    @field_validator("quota_json")
    @classmethod
    def _check_quota(cls, v: dict[str, Any]) -> dict[str, Any]:
        return _validate_quota_json(v)


class TenantUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    plan: TenantPlan | None = None
    quota_json: dict[str, Any] | None = None
    settings_json: dict[str, Any] | None = None

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("Tenant name must not be empty")
        return s

    @field_validator("quota_json")
    @classmethod
    def _check_quota(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        if v is None:
            return None
        return _validate_quota_json(v)


class TenantSuspendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class TenantItem(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    status: str
    plan: str
    is_default: bool
    quota_json: dict[str, Any] = Field(default_factory=dict)
    settings_json: dict[str, Any] = Field(default_factory=dict)
    user_count: int = 0
    datasource_count: int = 0
    domain_count: int = 0
    created_at: datetime
    updated_at: datetime


class TenantListResponse(BaseModel):
    items: list[TenantItem]
    total: int
    page: int
    page_size: int


class TenantCreateResponse(BaseModel):
    tenant: TenantItem
    initial_admin_id: uuid.UUID
    initial_admin_username: str


class TenantStatusActionResponse(BaseModel):
    tenant: TenantItem
    revoked_sessions: int = 0
