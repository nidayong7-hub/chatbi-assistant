"""Pydantic schemas for /api/v1/datasources/{id}/explorer/* (aligned with contracts.ts)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ClsStatus = Literal["normal", "masked", "denied"]


class ExplorerColumnSchema(BaseModel):
    name: str
    cn: str
    type: str
    key: str = ""
    cls: ClsStatus = "normal"
    semantic: str = ""
    semantic_mappings: list[str] = Field(default_factory=list)


class ExplorerMetricRefSchema(BaseModel):
    code: str
    name: str
    expr: str


class ExplorerGoldenSqlRefSchema(BaseModel):
    q: str
    sql: str


class ExplorerTableSchema(BaseModel):
    id: str
    dsId: str  # noqa: N815
    dsName: str
    schema_name: str = Field(alias="schema")
    type: Literal["TABLE", "VIEW", "TEMP TABLE"] = "TABLE"
    cnName: str  # noqa: N815
    rowsEst: str  # noqa: N815
    domain: str
    domainKey: Literal["sales", "finance", "excel"] = "sales"  # noqa: N815
    domainCode: str | None = None  # noqa: N815
    certified: bool = False
    guardrail: str
    columns: list[ExplorerColumnSchema] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    metrics: list[ExplorerMetricRefSchema] = Field(default_factory=list)
    goldenSqls: list[ExplorerGoldenSqlRefSchema] = Field(default_factory=list)  # noqa: N815

    model_config = {"populate_by_name": True}


class ExplorerTreeResponse(BaseModel):
    datasource_id: str
    datasource_name: str
    tables: list[ExplorerTableSchema]


class ExplorerTableSchemaResponse(BaseModel):
    datasource_id: str
    table: str
    columns: list[ExplorerColumnSchema]
    rows_est: str | None = None
    guardrail: str | None = None


class ExplorerPreviewRequest(BaseModel):
    page: int = Field(default=1, ge=1)
    page_size: int | None = Field(default=None, ge=1, le=200)
    limit: int = Field(default=50, ge=1, le=200)


class ExplorerPreviewResponse(BaseModel):
    tableId: str  # noqa: N815
    datasourceId: str  # noqa: N815
    columns: list[str]
    limit: int
    hasMore: bool  # noqa: N815
    rows: list[dict[str, Any]]
    durationMs: int  # noqa: N815
    traceId: str  # noqa: N815
    auditWritten: bool = True  # noqa: N815
    executionTrack: str = "explorer_preview"  # noqa: N815
    guardrailStatus: str = "PASS"  # noqa: N815
    page: int = 1
    offset: int = 0
