"""Pydantic schemas for /api/v1/datasources (aligned with frontend contracts.ts)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CreateDatasourceRequest(BaseModel):
    """Payload accepted by POST /datasources and POST /datasources/test."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    engine: str = Field(min_length=1, max_length=64)
    host: str = Field(default="", max_length=255)
    port: int = Field(default=5432, ge=0, le=65535)
    database: str = Field(default="", max_length=128)
    username: str = Field(default="", max_length=128)
    password: str = Field(default="", max_length=512, repr=False)
    description: str = Field(default="", max_length=500)
    schema_name: str | None = Field(default=None, alias="schema", max_length=128)
    allow_unmodeled_query: bool = True
    ssl: bool = False
    ssl_mode: str | None = Field(default=None, max_length=32)
    ssl_ca: str | None = Field(default=None, max_length=512)
    default_timeout_seconds: int = Field(default=30, ge=1, le=300)
    max_rows: int = Field(default=10000, ge=1, le=100000)


class UpdateDatasourceRequest(BaseModel):
    """Partial update payload for PATCH /datasources/{id}."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=0, le=65535)
    database: str | None = Field(default=None, max_length=128)
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=512, repr=False)
    description: str | None = Field(default=None, max_length=500)
    schema_name: str | None = Field(default=None, alias="schema", max_length=128)
    ssl: bool | None = None
    ssl_mode: str | None = Field(default=None, max_length=32)
    ssl_ca: str | None = Field(default=None, max_length=512)
    allow_unmodeled_query: bool | None = None
    is_active: bool | None = None
    default_timeout_seconds: int | None = Field(default=None, ge=1, le=300)
    max_rows: int | None = Field(default=None, ge=1, le=100000)
    confirm_database_change: bool = False


class DatasourceItemResponse(BaseModel):
    """Frontend-aligned DatasourceItem response (never exposes encrypted or raw credentials)."""

    id: str
    name: str
    engine: str
    cat: Literal["oltp", "olap", "file", "phase2"]
    phase: Literal["一期", "二期规划"] = "一期"
    status: Literal["在线", "运行中", "异步作业"] = "在线"
    latency: str
    host: str
    color: str
    bg: str
    abbr: str
    note: str
    defaultTable: str | None = None  # noqa: N815
    # Non-sensitive backend metadata fields
    is_read_only: bool = True
    allow_unmodeled_query: bool = True
    is_active: bool = True
    default_timeout_seconds: int = 30
    max_rows: int = 10000
    last_tested_at: datetime | None = None
    last_test_status: str | None = None
    created_at: datetime | None = None


class DatasourceTestResponse(BaseModel):
    """Result returned by POST /datasources/test and POST /datasources/{id}/test."""

    ok: bool
    latency_ms: int = Field(ge=0)
    server_version: str | None = None
    is_read_only_verified: bool | None = None
    error_message: str | None = None


class DeleteDatasourceResponse(BaseModel):
    ok: bool = True
    id: uuid.UUID
