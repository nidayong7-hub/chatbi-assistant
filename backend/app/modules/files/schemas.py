"""Pydantic schemas for /api/v1/files endpoints (aligned with frontend contracts.ts)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class ExcelSchemaColumnSchema(BaseModel):
    raw: str
    clean: str
    type: Literal["VARCHAR", "DATE", "DECIMAL(18,2)", "DOUBLE", "INTEGER"]
    role: Literal["维度", "指标", "时间字段"]
    sample: str


class FileUploadResponse(BaseModel):
    file_id: str
    table_name: str
    schema_name: str
    row_count: int
    columns: list[ExcelSchemaColumnSchema]
    sample_rows: list[list[str]]
    ttl_hours: int
    expires_at: datetime
    datasource_id: str | None = None
    skipped_rows: int = 0


class UploadedFileItem(BaseModel):
    id: uuid.UUID
    original_filename: str
    file_ext: str
    schema_name: str | None
    table_name: str | None
    datasource_id: uuid.UUID | None
    size_bytes: int
    row_count: int | None
    ttl_hours: int
    expires_at: datetime | None
    status: str
    created_at: datetime


class CleanupExpiredResponse(BaseModel):
    cleaned_count: int
    removed_files: int
