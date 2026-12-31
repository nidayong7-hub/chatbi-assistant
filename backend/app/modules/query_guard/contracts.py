"""Contracts for the sqlglot AST QueryGuardrail and security context."""

from __future__ import annotations

import uuid
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from app.db.models.tenant import DEFAULT_TENANT_CODE, DEFAULT_TENANT_ID, DEFAULT_TENANT_NAME

CLSAction = Literal["deny", "mask_hash", "mask_partial", "allow"]


class UserSecurityContext(BaseModel):
    """Authenticated caller identity, tenant boundary, RBAC roles, and ABAC attributes."""

    user_id: uuid.UUID
    tenant_id: uuid.UUID = DEFAULT_TENANT_ID
    tenant_code: str = DEFAULT_TENANT_CODE
    tenant_name: str = DEFAULT_TENANT_NAME
    acting_tenant_id: uuid.UUID | None = None
    acting_tenant_code: str | None = None
    acting_tenant_name: str | None = None
    tenant_count: int = 1
    multi_tenant_enabled: bool = False
    username: str
    email: str
    roles: list[str] = Field(default_factory=list)
    tier: Literal["viewer", "analyst", "admin"] | None = None
    can_export: bool = False
    data_groups: list[str] = Field(default_factory=list)
    data_group_names: list[str] = Field(default_factory=list)
    attributes_json: dict[str, Any] = Field(default_factory=dict)
    allowed_domain_ids: list[uuid.UUID] = Field(default_factory=list)

    capabilities: list[str] | None = None
    scopes: dict[uuid.UUID, dict[str, Any]] | None = None
    rejected: dict[uuid.UUID, str] = Field(default_factory=dict)
    revision: int = 0
    properties: dict[str, list[str]] = Field(default_factory=dict)

    @property
    def effective_tenant_id(self) -> uuid.UUID:
        return self.acting_tenant_id or self.tenant_id

    @property
    def effective_tenant_code(self) -> str:
        return self.acting_tenant_code or self.tenant_code

    @property
    def effective_tenant_name(self) -> str:
        return self.acting_tenant_name or self.tenant_name

    @property
    def is_super_admin(self) -> bool:
        return "super_admin" in self.roles

    @property
    def is_tenant_admin(self) -> bool:
        return "admin" in self.roles

    @property
    def is_any_admin(self) -> bool:
        return self.is_super_admin or self.is_tenant_admin

    @property
    def stamp(self) -> str:
        import hashlib
        import json

        return hashlib.sha256(
            json.dumps(self.model_dump(mode="json"), sort_keys=True).encode()
        ).hexdigest()

    def permits(self, op: str) -> bool:
        return self.capabilities is not None and op in self.capabilities

    def dataset_allowed(self, dataset_id: uuid.UUID, domain_id: uuid.UUID) -> bool:
        if self.scopes is None:
            return domain_id in self.allowed_domain_ids
        return (
            self.scopes.get(dataset_id, {}).get("domain") == str(domain_id)
            and domain_id in self.allowed_domain_ids
        )

    def require(self, op: str) -> None:
        from app.core.errors import ForbiddenError

        if not self.permits(op):
            raise ForbiddenError("未授予此操作", code="OPERATION_FORBIDDEN")

    def has_role(self, role: str) -> bool:
        if role == "admin" and "super_admin" in self.roles:
            return True
        return role in self.roles

    def has_any_role(self, roles: tuple[str, ...] | list[str]) -> bool:
        role_set = set(self.roles)
        if "super_admin" in role_set and "admin" in roles:
            return True
        return any(role in role_set for role in roles)


class RLSPredicateRule(BaseModel):
    """Single row-level security predicate definition passed to the AST rewriter."""

    policy_name: str
    predicate_json: dict[str, Any]
    scope: dict[str, Any] | None = None


class CLSRule(BaseModel):
    """Single column-level security action rule."""

    column_name: str
    action: CLSAction
    conditions: list[dict[str, Any]] = Field(default_factory=list)
    mask_config_json: dict[str, Any] = Field(default_factory=dict)


class DatasetGuardConfig(BaseModel):
    """Per-dataset allowlist and governance rules enforced on every SQL query."""

    dataset_id: uuid.UUID | None
    single_table_only: bool = False
    datasource_id: uuid.UUID
    dialect: str
    allowed_tables: list[str] = Field(default_factory=list)
    allowed_columns: list[str] = Field(default_factory=list)
    default_time_column: str | None = None
    allow_track2_sql: bool = False
    max_rows: int = Field(default=1000, ge=1, le=100000)
    rls_rules: list[RLSPredicateRule] = Field(default_factory=list)
    cls_rules: list[CLSRule] = Field(default_factory=list)


class GuardedQueryResult(BaseModel):
    """Validated, rewritten SQL emitted by QueryGuardrail before datasource execution."""

    original_sql: str
    guarded_sql: str
    dialect: str
    referenced_tables: list[str] = Field(default_factory=list)
    applied_rls_policies: list[str] = Field(default_factory=list)
    applied_cls_columns: list[str] = Field(default_factory=list)
    enforced_limit: int = Field(ge=1)
    warnings: list[str] = Field(default_factory=list)


@runtime_checkable
class QueryGuardrail(Protocol):
    """Protocol for AST-based SQL security validation, RLS/CLS injection, and dialect output."""

    def validate_and_rewrite(
        self,
        sql: str,
        *,
        user_ctx: UserSecurityContext,
        dataset_cfg: DatasetGuardConfig,
        source_dialect: str | None = None,
    ) -> GuardedQueryResult:
        """Parse, verify read-only allowlist, inject RLS/CLS + LIMIT, and transpile SQL."""
        ...
