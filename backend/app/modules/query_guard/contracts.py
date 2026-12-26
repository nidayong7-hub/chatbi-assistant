"""Contracts for the sqlglot AST QueryGuardrail and security context."""

from __future__ import annotations

import uuid
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

CLSAction = Literal["deny", "mask_hash", "mask_partial", "allow"]


class UserSecurityContext(BaseModel):
    """Authenticated caller identity, RBAC roles, and ABAC row-access attributes."""

    user_id: uuid.UUID
    username: str
    email: str
    roles: list[str] = Field(default_factory=list)
    attributes_json: dict[str, Any] = Field(default_factory=dict)
    allowed_domain_ids: list[uuid.UUID] = Field(default_factory=list)

    def has_role(self, role: str) -> bool:
        return role in self.roles

    def has_any_role(self, roles: tuple[str, ...] | list[str]) -> bool:
        role_set = set(self.roles)
        return any(role in role_set for role in roles)


class RLSPredicateRule(BaseModel):
    """Single row-level security predicate definition passed to the AST rewriter."""

    policy_name: str
    predicate_json: dict[str, Any]


class CLSRule(BaseModel):
    """Single column-level security action rule."""

    column_name: str
    action: CLSAction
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
