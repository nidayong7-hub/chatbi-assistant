"""Simplified access control grammar.

Single source of truth per tenant stored in ``access_state.config``:
- 3 functional tiers: ``viewer`` < ``analyst`` < ``admin`` (plus platform ``super_admin``)
- Export toggle: ``can_export`` (controls ``results:export``)
- Attribute dictionary + multi-value user attributes (OIDC-sync friendly, no org tree)
- Flat AND row filter conditions per (role, dataset); fail-closed on missing/empty attributes
- 3-level column protection: ``allow`` | ``mask_partial`` | ``deny`` (unclassified -> ``deny``)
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


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Attribute(Strict):
    name: Name
    options: list[Value] = Field(default_factory=list, max_length=200)


class Membership(Strict):
    """Multi-value user attributes keyed by attribute name (OIDC-ready)."""

    values: dict[Name, list[Value]] = Field(default_factory=dict, max_length=100)


class Account(Membership):
    id: UUID | None = None
    username: Name
    display_name: Name
    email: str = Field(default="", max_length=255)
    password: SecretStr | None = None
    roles: list[Name] = Field(max_length=50)
    active: bool = True


class RoleDef(Strict):
    """Functional tier + export toggle for a tenant business role."""

    tier: Tier = "viewer"
    can_export: bool = False


class RoleSpec(Strict):
    name: Name
    tier: Tier = "viewer"
    can_export: bool = False
    copy_from: Name | None = None


class AttributeFilter(Strict):
    """Flat equality/membership predicate: dataset column IN user.values[attribute]."""

    column: Value
    attribute: Name


class Policy(Strict):
    role: Name
    dataset: UUID
    mode: RowMode = "all_rows"
    filters: list[AttributeFilter] = Field(default_factory=list, max_length=20)
    columns: dict[Value, Level] = Field(default_factory=dict, max_length=1000)

    @model_validator(mode="after")
    def valid_scope(self) -> Policy:
        if self.mode == "all_rows" and self.filters:
            raise ValueError("全部行模式下不可设置属性过滤条件")
        if self.mode == "by_attributes" and not self.filters:
            raise ValueError("按属性过滤模式需至少配置一个条件")
        return self


class PolicyRef(Strict):
    role: Name
    dataset: UUID


class Config(Strict):
    attributes: dict[str, Attribute] = Field(default_factory=dict)
    members: dict[str, Membership] = Field(default_factory=dict)
    role_defs: dict[str, RoleDef] = Field(default_factory=dict)
    policies: list[Policy] = Field(default_factory=list)
    # Explicit per-dataset classified column inventory (keyed by str(dataset_id)).
    # Any column absent from this list (e.g. schema drift or after physical rebind)
    # defaults to "deny" for ALL tiers, including admin.
    dataset_classified: dict[str, list[str]] = Field(default_factory=dict)


class Edit(Strict):
    revision: int = Field(ge=0)
    account: Account | None = None
    role: RoleSpec | None = None
    delete_role: Name | None = None
    attribute: Attribute | None = None
    policy: Policy | None = None
    delete_policy: PolicyRef | None = None

    @model_validator(mode="after")
    def single_edit(self) -> Edit:
        if sum(v is not None for k, v in self if k != "revision") != 1:
            raise ValueError("每次只能提交一项变更")
        return self
