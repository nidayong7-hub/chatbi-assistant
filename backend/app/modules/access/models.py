"""Redesigned V3 access control grammar.

Single source of truth per tenant stored in ``access_state.config``:
- 1 functional identity per user (built-in role): ``viewer`` | ``analyst`` | ``admin``
  (plus platform ``super_admin`` isolated to tenant lifecycle management)
- Multiple data permission groups (``data_groups``) per user:
  - Domain-level batch grants (with optional exclusions) + extra individual datasets
  - Unified row rule: ``all_rows`` or ``by_attributes`` with reusable column matching
    and explicit ``when_column_absent`` policy (default ``allow_all``)
  - Sensitive-first column rule: ordinary columns default ``allow``; sensitive columns
    (semantic ``is_sensitive``/``no_egress`` + glob patterns) apply ``sensitive_action``
  - Per-dataset overrides for row mode / filters / column exceptions
  - Export toggle ``can_export`` at the data-group level (admin always permits export)
- User attribute dictionary + multi-value user labels (OIDC-sync friendly)
- Non-blocking ``known_columns`` baseline for schema-drift review reminders (never locks out admin)
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Value = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Tier = Literal["viewer", "analyst", "admin"]
Level = Literal["allow", "mask_partial", "deny"]
RowMode = Literal["all_rows", "by_attributes"]
AbsentColumnPolicy = Literal["allow_all", "deny_all"]
OverrideRowMode = Literal["inherit", "all_rows", "by_attributes", "deny_all"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Attribute(Strict):
    """Tenant-scoped user label definition (OIDC-sync friendly)."""

    name: Name
    label: str = Field(default="", max_length=64)
    options: list[Value] = Field(default_factory=list, max_length=200)


class DomainGrant(Strict):
    """Batch dataset authorization by semantic domain."""

    domain_id: UUID
    include_future: bool = True
    include_datasets: list[UUID] = Field(default_factory=list, max_length=500)
    exclude_datasets: list[UUID] = Field(default_factory=list, max_length=500)


class RowCondition(Strict):
    """Reusable attribute-to-column binding applied across all granted datasets."""

    attribute: Name
    match_columns: list[Value] = Field(min_length=1, max_length=50)


class RowRule(Strict):
    """Group-level default row filtering rule."""

    mode: RowMode = "all_rows"
    conditions: list[RowCondition] = Field(default_factory=list, max_length=20)
    when_column_absent: AbsentColumnPolicy = "allow_all"

    @model_validator(mode="after")
    def valid_row_rule(self) -> RowRule:
        if self.mode == "all_rows" and self.conditions:
            raise ValueError("全部行模式下不可设置属性过滤条件")
        if self.mode == "by_attributes" and not self.conditions:
            raise ValueError("按属性过滤模式需至少配置一个条件")
        return self


class ColumnRule(Strict):
    """Group-level sensitive column protection rule (ordinary columns default allow)."""

    sensitive_action: Level = "mask_partial"
    match_columns: list[Value] = Field(default_factory=list, max_length=200)


class AttributeFilter(Strict):
    """Flat equality/membership predicate: dataset column IN user.values[attribute]."""

    column: Value
    attribute: Name


class DatasetOverride(Strict):
    """Optional per-dataset exception overriding a DataGroup's default row/column rules."""

    row_mode: OverrideRowMode = "inherit"
    filters: list[AttributeFilter] = Field(default_factory=list, max_length=20)
    columns: dict[Value, Level] = Field(default_factory=dict, max_length=1000)

    @model_validator(mode="after")
    def valid_override(self) -> DatasetOverride:
        if self.row_mode == "by_attributes" and not self.filters:
            raise ValueError("单表按属性过滤覆盖需至少配置一个条件")
        if self.row_mode != "by_attributes" and self.filters:
            raise ValueError("仅按属性过滤模式下可配置单表过滤条件")
        return self


class DataGroup(Strict):
    """Reusable data permission group defining datasets, rows, sensitive columns, and export."""

    id: Name
    name: Name
    description: str = Field(default="", max_length=255)
    can_export: bool = False
    domains: list[DomainGrant] = Field(default_factory=list, max_length=100)
    extra_datasets: list[UUID] = Field(default_factory=list, max_length=500)
    row_rule: RowRule = Field(default_factory=RowRule)
    column_rule: ColumnRule = Field(default_factory=ColumnRule)
    overrides: dict[str, DatasetOverride] = Field(default_factory=dict, max_length=500)


class MemberBinding(Strict):
    """User data group bindings and multi-value attribute labels."""

    groups: list[Name] = Field(default_factory=list, max_length=50)
    values: dict[Name, list[Value]] = Field(default_factory=dict, max_length=100)


# Backward-friendly alias for internal callers/tests.
Membership = MemberBinding


class Account(Strict):
    """Single-dialog user create/edit payload: identity + data groups + labels."""

    id: UUID | None = None
    username: Name
    display_name: Name
    email: str = Field(default="", max_length=255)
    password: SecretStr | None = None
    tier: Tier | None = None
    is_super_admin: bool = False
    groups: list[Name] = Field(default_factory=list, max_length=50)
    values: dict[Name, list[Value]] = Field(default_factory=dict, max_length=100)
    active: bool = True


class GroupCopy(Strict):
    """Duplicate an existing data permission group under a new name/id."""

    source_id: Name
    id: Name | None = None
    name: Name


class AckColumns(Strict):
    """Mark a dataset's newly added columns as reviewed (clears drift reminder)."""

    dataset_id: UUID
    columns: list[Value] = Field(default_factory=list, max_length=1000)


class Config(Strict):
    """Per-tenant V3 access configuration stored in access_state.config."""

    version: int = 3
    attributes: dict[str, Attribute] = Field(default_factory=dict)
    data_groups: dict[str, DataGroup] = Field(default_factory=dict)
    members: dict[str, MemberBinding] = Field(default_factory=dict)
    # Non-blocking schema-drift baseline (keyed by str(dataset_id)).
    # Used only to surface "N new columns pending review" reminders — never locks out admin.
    known_columns: dict[str, list[str]] = Field(default_factory=dict)
    rebound_datasets: list[str] = Field(default_factory=list)


class Edit(Strict):
    """Single atomic access configuration mutation protected by optimistic revision lock."""

    revision: int = Field(ge=0)
    account: Account | None = None
    group: DataGroup | None = None
    copy_group: GroupCopy | None = None
    delete_group: Name | None = None
    attribute: Attribute | None = None
    delete_attribute: Name | None = None
    ack_columns: AckColumns | None = None

    @model_validator(mode="after")
    def single_edit(self) -> Edit:
        if sum(v is not None for k, v in self if k != "revision") != 1:
            raise ValueError("每次只能提交一项变更")
        return self
