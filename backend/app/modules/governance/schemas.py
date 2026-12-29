"""Pydantic v2 schemas and strict allowlist validators for governance APIs."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.query_guard.contracts import CLSAction
from app.modules.query_guard.rules import IDENTIFIER_RE

USERNAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{1,63}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ATTR_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
RESERVED_ATTR_KEYS = frozenset({"__proto__", "constructor", "prototype", "__class__", "__dict__"})

SubjectType = Literal["all", "role", "user"]
DomainSubjectType = Literal["role", "user"]
DomainPermissionLevel = Literal["read", "manage"]
RLSOperator = Literal["eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte"]

ALLOWED_BYPASS_ROLES = frozenset(
    {"super_admin", "admin", "developer", "data_steward", "analyst", "viewer"}
)


def validate_attributes_dict(value: dict[str, Any]) -> dict[str, Any]:
    """Validate ABAC attributes_json to prevent prototype/injection/nested payloads."""
    if len(value) > 50:
        raise ValueError("attributes_json supports at most 50 keys")
    cleaned: dict[str, Any] = {}
    for raw_key, raw_val in value.items():
        key = str(raw_key).strip()
        if not ATTR_KEY_RE.match(key) or key in RESERVED_ATTR_KEYS:
            raise ValueError(
                f"Invalid attribute key '{key}': must match {ATTR_KEY_RE.pattern} "
                "and not be reserved"
            )
        if isinstance(raw_val, list):
            if len(raw_val) > 100:
                raise ValueError(f"Attribute '{key}' list supports at most 100 items")
            clean_list: list[Any] = []
            for item in raw_val:
                if item is None or isinstance(item, (bool, int, float)):
                    clean_list.append(item)
                elif isinstance(item, str):
                    if len(item) > 128:
                        raise ValueError(f"Attribute '{key}' string item exceeds 128 chars")
                    clean_list.append(item.strip())
                else:
                    raise ValueError(f"Attribute '{key}' list items must be scalars")
            cleaned[key] = clean_list
        elif raw_val is None or isinstance(raw_val, (bool, int, float)):
            cleaned[key] = raw_val
        elif isinstance(raw_val, str):
            if len(raw_val) > 256:
                raise ValueError(f"Attribute '{key}' string value exceeds 256 chars")
            cleaned[key] = raw_val.strip()
        else:
            raise ValueError(f"Attribute '{key}' must be a JSON scalar or list of scalars")
    return cleaned


def validate_identifier(name: str, field_label: str) -> str:
    cleaned = name.strip()
    if not IDENTIFIER_RE.match(cleaned):
        raise ValueError(
            f"Invalid {field_label} '{name}': must match SQL identifier {IDENTIFIER_RE.pattern}"
        )
    return cleaned


# ---------------------------------------------------------------------------
# Users & Roles
# ---------------------------------------------------------------------------
class GovernanceUserItem(BaseModel):
    """Admin-facing user representation (strictly excludes password_hash)."""

    id: uuid.UUID
    tenant_id: uuid.UUID
    username: str
    email: str
    display_name: str
    is_active: bool
    roles: list[str] = Field(default_factory=list)
    role_ids: list[uuid.UUID] = Field(default_factory=list)
    attributes_json: dict[str, Any] = Field(default_factory=dict)
    active_session_count: int = 0
    last_login_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class GovernanceUserListResponse(BaseModel):
    items: list[GovernanceUserItem]
    total: int
    page: int
    page_size: int


class GovernanceUserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=2, max_length=64)
    email: str = Field(min_length=5, max_length=255)
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=256, repr=False)
    is_active: bool = True
    roles: list[str] = Field(min_length=1, max_length=10)
    attributes_json: dict[str, Any] = Field(default_factory=dict)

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

    @field_validator("display_name")
    @classmethod
    def _check_display_name(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("display_name must not be empty")
        return s

    @field_validator("roles")
    @classmethod
    def _check_roles(cls, v: list[str]) -> list[str]:
        deduped = list(dict.fromkeys(r.strip().lower() for r in v if r.strip()))
        if not deduped:
            raise ValueError("At least one valid role is required")
        return deduped

    @field_validator("attributes_json")
    @classmethod
    def _check_attrs(cls, v: dict[str, Any]) -> dict[str, Any]:
        return validate_attributes_dict(v)


class GovernanceUserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str | None = Field(default=None, min_length=5, max_length=255)
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    is_active: bool | None = None
    roles: list[str] | None = Field(default=None, min_length=1, max_length=10)
    attributes_json: dict[str, Any] | None = None

    @field_validator("email")
    @classmethod
    def _check_email(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip().lower()
        if not EMAIL_RE.match(s):
            raise ValueError("Invalid email address format")
        return s

    @field_validator("display_name")
    @classmethod
    def _check_display_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("display_name must not be empty")
        return s

    @field_validator("roles")
    @classmethod
    def _check_roles(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        deduped = list(dict.fromkeys(r.strip().lower() for r in v if r.strip()))
        if not deduped:
            raise ValueError("At least one valid role is required")
        return deduped

    @field_validator("attributes_json")
    @classmethod
    def _check_attrs(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        if v is None:
            return None
        return validate_attributes_dict(v)


class GovernanceResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_password: str = Field(min_length=8, max_length=256, repr=False)


class GovernanceResetPasswordResponse(BaseModel):
    user_id: uuid.UUID
    sessions_revoked: int
    ok: bool = True


class GovernanceRoleItem(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    scope: str = "tenant"
    is_system: bool
    member_count: int
    capabilities: list[str] = Field(default_factory=list)


class GovernanceRoleListResponse(BaseModel):
    items: list[GovernanceRoleItem]


# ---------------------------------------------------------------------------
# Governance UI Options (Domains & Datasets metadata for selectors)
# ---------------------------------------------------------------------------
class GovernanceDatasetOption(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    domain_id: uuid.UUID
    domain_code: str
    domain_name: str
    datasource_id: uuid.UUID
    datasource_name: str
    source_schema: str | None
    source_table: str
    columns: list[str] = Field(default_factory=list)
    is_active: bool


class GovernanceDomainOption(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    is_active: bool
    egress_dlp_level: str


class GovernanceOptionsResponse(BaseModel):
    domains: list[GovernanceDomainOption]
    datasets: list[GovernanceDatasetOption]


# ---------------------------------------------------------------------------
# Domain Permissions
# ---------------------------------------------------------------------------
class DomainPermissionItem(BaseModel):
    id: uuid.UUID
    domain_id: uuid.UUID
    domain_code: str
    domain_name: str
    subject_type: DomainSubjectType
    subject_id: uuid.UUID
    subject_name: str
    permission: DomainPermissionLevel
    is_active: bool
    created_at: datetime
    updated_at: datetime


class DomainPermissionListResponse(BaseModel):
    items: list[DomainPermissionItem]


class DomainPermissionUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain_id: uuid.UUID
    subject_type: DomainSubjectType
    subject_id: uuid.UUID
    permission: DomainPermissionLevel = "read"
    is_active: bool = True


class DomainPermissionBatchPutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[DomainPermissionUpsertRequest] = Field(max_length=200)


class DeleteGovernanceResponse(BaseModel):
    ok: bool = True
    id: uuid.UUID


# ---------------------------------------------------------------------------
# RLS Policies
# ---------------------------------------------------------------------------
class RLSPredicateSpec(BaseModel):
    """Strict allowlisted structure for AST-injected RLS predicates."""

    model_config = ConfigDict(extra="forbid")

    column: str = Field(min_length=1, max_length=64)
    op: RLSOperator = "in"
    attr_key: str | None = Field(default=None, max_length=64)
    value: str | int | float | bool | None = None
    values: list[str | int | float | bool] | None = Field(default=None, max_length=100)
    allow_wildcard: bool = False
    bypass_roles: list[str] = Field(default_factory=list, max_length=10)
    column_quoted: bool = False

    @field_validator("column")
    @classmethod
    def _check_column(cls, v: str) -> str:
        return validate_identifier(v, "RLS column")

    @field_validator("attr_key")
    @classmethod
    def _check_attr_key(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            return None
        if not ATTR_KEY_RE.match(s) or s in RESERVED_ATTR_KEYS:
            raise ValueError(f"Invalid attr_key '{s}'")
        return s

    @field_validator("bypass_roles")
    @classmethod
    def _check_bypass_roles(cls, v: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(r.strip().lower() for r in v if r.strip()))
        invalid = [r for r in cleaned if r not in ALLOWED_BYPASS_ROLES]
        if invalid:
            raise ValueError(f"Unsupported bypass_roles: {invalid}")
        return cleaned

    @model_validator(mode="after")
    def _check_value_source(self) -> RLSPredicateSpec:
        sources = sum(
            [
                self.attr_key is not None,
                self.value is not None,
                self.values is not None,
            ]
        )
        if sources != 1:
            raise ValueError(
                "RLS predicate must specify exactly one of: attr_key, value, or values"
            )
        if self.values is not None and len(self.values) == 0:
            raise ValueError("RLS predicate values list must not be empty")
        if self.op in ("in", "not_in") and self.value is not None:
            raise ValueError("Use 'values' or 'attr_key' for in/not_in operators")
        return self

    def to_storage_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "column": self.column,
            "op": self.op,
        }
        if self.attr_key is not None:
            out["attr_key"] = self.attr_key
        elif self.values is not None:
            out["values"] = list(self.values)
        else:
            out["value"] = self.value
        if self.allow_wildcard:
            out["allow_wildcard"] = True
        if self.bypass_roles:
            out["bypass_roles"] = list(self.bypass_roles)
        if self.column_quoted:
            out["column_quoted"] = True
        return out


class RLSPolicyItem(BaseModel):
    id: uuid.UUID
    dataset_id: uuid.UUID
    dataset_code: str
    dataset_name: str
    domain_id: uuid.UUID
    domain_code: str
    name: str
    description: str
    subject_type: SubjectType
    subject_id: uuid.UUID | None
    subject_name: str
    predicate_json: dict[str, Any]
    priority: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class RLSPolicyListResponse(BaseModel):
    items: list[RLSPolicyItem]


class RLSPolicyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: uuid.UUID
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    subject_type: SubjectType = "all"
    subject_id: uuid.UUID | None = None
    predicate: RLSPredicateSpec
    priority: int = Field(default=100, ge=1, le=10000)
    is_active: bool = True

    @model_validator(mode="after")
    def _check_subject(self) -> RLSPolicyCreate:
        if self.subject_type == "all" and self.subject_id is not None:
            raise ValueError("subject_id must be null when subject_type is 'all'")
        if self.subject_type != "all" and self.subject_id is None:
            raise ValueError("subject_id is required when subject_type is 'role' or 'user'")
        return self


class RLSPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    subject_type: SubjectType | None = None
    subject_id: uuid.UUID | None = None
    predicate: RLSPredicateSpec | None = None
    priority: int | None = Field(default=None, ge=1, le=10000)
    is_active: bool | None = None


# ---------------------------------------------------------------------------
# CLS Policies
# ---------------------------------------------------------------------------
class CLSMaskConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prefix: int = Field(default=3, ge=0, le=8)
    suffix: int = Field(default=4, ge=0, le=8)
    mask: str = Field(default="****", min_length=1, max_length=12)

    @field_validator("mask")
    @classmethod
    def _check_mask_token(cls, v: str) -> str:
        if any(ch in v for ch in ("'", '"', ";", "\n", "\r", "\x00")):
            raise ValueError("mask token contains forbidden characters")
        return v


class CLSPolicyItem(BaseModel):
    id: uuid.UUID
    dataset_id: uuid.UUID
    dataset_code: str
    dataset_name: str
    domain_id: uuid.UUID
    domain_code: str
    column_name: str
    subject_type: SubjectType
    subject_id: uuid.UUID | None
    subject_name: str
    action: CLSAction
    mask_config_json: dict[str, Any]
    is_active: bool
    created_at: datetime
    updated_at: datetime


class CLSPolicyListResponse(BaseModel):
    items: list[CLSPolicyItem]


class CLSPolicyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: uuid.UUID
    column_name: str = Field(min_length=1, max_length=64)
    subject_type: SubjectType = "role"
    subject_id: uuid.UUID | None = None
    action: CLSAction = "mask_partial"
    mask_config: CLSMaskConfig = Field(default_factory=CLSMaskConfig)
    is_active: bool = True

    @field_validator("column_name")
    @classmethod
    def _check_col(cls, v: str) -> str:
        return validate_identifier(v, "CLS column_name")

    @model_validator(mode="after")
    def _check_subject(self) -> CLSPolicyCreate:
        if self.subject_type == "all" and self.subject_id is not None:
            raise ValueError("subject_id must be null when subject_type is 'all'")
        if self.subject_type != "all" and self.subject_id is None:
            raise ValueError("subject_id is required when subject_type is 'role' or 'user'")
        return self


class CLSPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    column_name: str | None = Field(default=None, min_length=1, max_length=64)
    subject_type: SubjectType | None = None
    subject_id: uuid.UUID | None = None
    action: CLSAction | None = None
    mask_config: CLSMaskConfig | None = None
    is_active: bool | None = None

    @field_validator("column_name")
    @classmethod
    def _check_col(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return validate_identifier(v, "CLS column_name")


# ---------------------------------------------------------------------------
# Effective Access Preview
# ---------------------------------------------------------------------------
class EffectiveAccessPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: uuid.UUID
    dataset_id: uuid.UUID | None = None
    domain_id: uuid.UUID | None = None
    table_ref: str | None = Field(default=None, max_length=200)


class EffectiveColumnCLSItem(BaseModel):
    column_name: str
    action: CLSAction
    matched_policy_ids: list[uuid.UUID] = Field(default_factory=list)
    mask_config_json: dict[str, Any] = Field(default_factory=dict)
    description: str


class EffectiveRLSMatchItem(BaseModel):
    policy_id: uuid.UUID
    name: str
    subject_type: SubjectType
    predicate_json: dict[str, Any]
    priority: int
    status: Literal["applied", "bypassed", "fail_closed"]
    detail: str


class EffectiveDomainAccessItem(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    access: Literal["admin", "manage", "read"]


class EffectiveAccessPreviewResponse(BaseModel):
    user_id: uuid.UUID
    username: str
    display_name: str
    is_active: bool
    roles: list[str]
    attributes_json: dict[str, Any]
    accessible_domains: list[EffectiveDomainAccessItem]
    target_domain_accessible: bool
    dataset_id: uuid.UUID | None = None
    dataset_code: str | None = None
    dataset_name: str | None = None
    table_ref: str | None = None
    dialect: str | None = None
    sample_sql: str | None = None
    guarded_sql: str | None = None
    fail_closed_triggered: bool = False
    applied_rls_policies: list[str] = Field(default_factory=list)
    applied_cls_columns: list[str] = Field(default_factory=list)
    matched_rls_policies: list[EffectiveRLSMatchItem] = Field(default_factory=list)
    column_policies: list[EffectiveColumnCLSItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    guardrail_error_code: str | None = None
    guardrail_error_detail: str | None = None
