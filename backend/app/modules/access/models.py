"""Closed authoring grammar. A scope is an OR of nonempty AND groups."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Value = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Op = Literal[
    "chat:ask",
    "explorer:read_registered",
    "dashboard:read",
    "results:export",
    "semantic:read",
    "trace:read",
    "trace:view_dev",
    "files:upload",
]
Level = Literal["allow", "mask_partial", "deny"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Organization(Strict):
    name: Name
    parent: Name | None = None
    code: Name | None = None


class Attribute(Strict):
    name: Name
    options: list[Value] = Field(default_factory=list, max_length=200)


class Membership(Strict):
    # Ordered: first is primary, subsequent entries are secondary.
    orgs: list[Name] = Field(default_factory=list, max_length=50)
    values: dict[Name, Value] = Field(default_factory=dict, max_length=100)


class Account(Membership):
    id: UUID | None = None
    username: Name
    display_name: Name
    email: str = Field(default="", max_length=255)
    password: SecretStr | None = None
    roles: list[Name] = Field(max_length=50)
    active: bool = True


class RoleSpec(Strict):
    name: Name
    operations: list[Op]
    copy_from: Name | None = None


class Condition(Strict):
    column: Value
    source: Literal["org", "primary", "tree", "attribute", "constant"]
    key: Value | None = None

    @model_validator(mode="after")
    def check_source(self) -> "Condition":
        if (self.source in ("attribute", "constant")) != bool(self.key):
            raise ValueError("请选择属性或输入匹配值")
        return self


Group = Annotated[list[Condition], Field(min_length=1, max_length=10)]
Groups = Annotated[list[Group], Field(max_length=12)]


class Policy(Strict):
    role: Name
    dataset: UUID
    all_rows: bool = False
    allow: Groups = Field(default_factory=list)
    deny: Groups = Field(default_factory=list)
    columns: dict[Value, Level] = Field(default_factory=dict, max_length=1000)
    binding: str = ""

    @model_validator(mode="after")
    def valid_scope(self) -> "Policy":
        if self.all_rows and self.allow:
            raise ValueError("全部记录不可同时设置允许条件")
        return self


class Draft(Strict):
    """Portable structure only. No physical field, binding, literal or account value."""

    role: Name
    resource: Name
    all_rows: bool = False
    allow: Groups = Field(default_factory=list)
    deny: Groups = Field(default_factory=list)
    columns: dict[Value, Level] = Field(default_factory=dict, max_length=1000)


class Template(Strict):
    version: Literal[2]
    organizations: list[Organization] = Field(max_length=500)
    attributes: list[Attribute] = Field(max_length=100)
    roles: list[RoleSpec] = Field(max_length=100)
    drafts: list[Draft] = Field(max_length=500)


class Config(Strict):
    organizations: dict[str, Organization] = Field(default_factory=dict)
    attributes: dict[str, Attribute] = Field(default_factory=dict)
    members: dict[str, Membership] = Field(default_factory=dict)
    operations: dict[str, list[Op]] = Field(default_factory=dict)
    policies: list[Policy] = Field(default_factory=list)
    drafts: list[Draft] = Field(default_factory=list)


class Edit(Strict):
    revision: int = Field(ge=0)
    account: Account | None = None
    role: RoleSpec | None = None
    organization: Organization | None = None
    attribute: Attribute | None = None
    policy: Policy | None = None
    template: Template | None = None

    @model_validator(mode="after")
    def single_edit(self) -> "Edit":
        if sum(v is not None for k, v in self if k != "revision") != 1:
            raise ValueError("每次只能提交一项变更")
        return self
