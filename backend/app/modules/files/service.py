"""Service managing CSV/XLSX ingest into isolated DuckDB sandboxes and TTL cleanup."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import duckdb
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, BadRequestError, ForbiddenError, NotFoundError
from app.core.logging import redact_text
from app.db.base import utc_now
from app.db.models.datasources import DataSource, UploadedFile
from app.modules.datasources.service import encrypt_credentials
from app.modules.files.parser import (
    ParsedTable,
    normalize_cell_for_type,
    parse_csv_bytes,
    parse_xlsx_bytes,
    sanitize_identifier,
)
from app.modules.files.schemas import (
    CleanupExpiredResponse,
    ExcelSchemaColumnSchema,
    FileUploadResponse,
    UploadedFileItem,
)
from app.modules.query_guard.contracts import UserSecurityContext

logger = logging.getLogger("app.files")

ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".csv", ".txt", ".xlsx"})
MIN_TTL_HOURS = 1
MAX_TTL_HOURS = 720  # 30 days hard cap


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _ingest_into_duckdb(
    duckdb_path: Path,
    schema_name: str,
    table_name: str,
    parsed: ParsedTable,
) -> int:
    """Create schema + typed table inside an isolated DuckDB file and bulk insert rows."""
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect(str(duckdb_path), read_only=False)
    try:
        q_schema = _quote_ident(schema_name)
        q_table = _quote_ident(table_name)
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {q_schema}")
        col_defs = ", ".join(f"{_quote_ident(col.clean)} {col.sql_type}" for col in parsed.headers)
        conn.execute(f"CREATE OR REPLACE TABLE {q_schema}.{q_table} ({col_defs})")

        placeholders = ", ".join("?" for _ in parsed.headers)
        col_list = ", ".join(_quote_ident(col.clean) for col in parsed.headers)
        insert_sql = f"INSERT INTO {q_schema}.{q_table} ({col_list}) VALUES ({placeholders})"  # noqa: S608

        typed_rows: list[list[Any]] = []
        for raw_row in parsed.rows:
            typed_rows.append(
                [
                    normalize_cell_for_type(raw_row[i], col.sql_type)
                    for i, col in enumerate(parsed.headers)
                ]
            )

        conn.executemany(insert_sql, typed_rows)
        conn.execute("CHECKPOINT")
        return len(typed_rows)
    finally:
        conn.close()


def _try_unlink_strict(path_str: str | None, storage_root: Path) -> tuple[bool, bool]:
    """Return (removed, failed). Missing files count as (False, False) (already gone)."""
    if not path_str:
        return False, False
    try:
        target = Path(path_str).resolve()
        root = storage_root.resolve()
        if not target.is_relative_to(root):
            return False, True
        if not target.exists():
            return False, False
        if target.is_file():
            target.unlink()
            return True, False
        return False, True
    except OSError:
        return False, True


class FileUploadService:
    """Handles validated file upload, DuckDB isolation, datasource linking, and TTL purge."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings
        self._storage_root = Path(settings.duckdb_storage_dir)

    async def ingest_file(
        self,
        *,
        filename: str,
        content: bytes,
        ttl_hours: int,
        user_ctx: UserSecurityContext,
    ) -> FileUploadResponse:
        safe_name = Path(filename or "upload.csv").name
        ext = Path(safe_name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise BadRequestError(
                f"Unsupported file extension '{ext}'. Allowed: {sorted(ALLOWED_EXTENSIONS)}",
                code="UNSUPPORTED_FILE_TYPE",
            )

        max_bytes = self._settings.max_upload_file_mb * 1024 * 1024
        if not content:
            raise BadRequestError("Uploaded file is empty", code="EMPTY_FILE")
        if len(content) > max_bytes:
            raise BadRequestError(
                f"File exceeds maximum allowed size ({self._settings.max_upload_file_mb} MB)",
                code="FILE_TOO_LARGE",
            )

        from sqlalchemy import func, or_

        from app.modules.tenants.service import enforce_tenant_quota

        tenant_id = user_ctx.effective_tenant_id
        now_check = utc_now()
        active_file_count = int(
            (
                await self._session.execute(
                    select(func.count(UploadedFile.id)).where(
                        UploadedFile.tenant_id == tenant_id,
                        UploadedFile.status == "ready",
                        or_(
                            UploadedFile.expires_at.is_(None),
                            UploadedFile.expires_at > now_check,
                        ),
                    )
                )
            ).scalar_one()
            or 0
        )
        await enforce_tenant_quota(
            self._session,
            tenant_id=tenant_id,
            quota_key="max_files",
            current_count=active_file_count,
        )

        bounded_ttl = max(MIN_TTL_HOURS, min(ttl_hours, MAX_TTL_HOURS))
        parsed = (
            await asyncio.to_thread(parse_xlsx_bytes, content)
            if ext == ".xlsx"
            else await asyncio.to_thread(parse_csv_bytes, content)
        )

        file_id = uuid.uuid4()
        sha256 = hashlib.sha256(content).hexdigest()
        tenant_id = user_ctx.effective_tenant_id
        tenant_dir = str(tenant_id)
        owner_dir = str(user_ctx.user_id)
        schema_name = f"sandbox_u{user_ctx.user_id.hex[:8]}"
        stem_slug = sanitize_identifier(Path(safe_name).stem, fallback="upload")
        table_name = f"{stem_slug}_{file_id.hex[:6]}"

        raw_path = self._storage_root / "uploads" / tenant_dir / owner_dir / f"{file_id.hex}{ext}"
        duckdb_path = (
            self._storage_root / "sandboxes" / tenant_dir / owner_dir / f"{file_id.hex}.duckdb"
        )

        async def _compensate_files() -> None:
            for p in (raw_path, duckdb_path):
                _, failed = await asyncio.to_thread(_try_unlink_strict, str(p), self._storage_root)
                if failed:
                    logger.warning("Compensation unlink failed for sandbox path: %s", p.name)

        try:
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(raw_path.write_bytes, content)
            row_count = await asyncio.to_thread(
                _ingest_into_duckdb,
                duckdb_path,
                schema_name,
                table_name,
                parsed,
            )

            now = utc_now()
            expires_at = now + timedelta(hours=bounded_ttl)

            # Register an isolated DuckDB DataSource record linked to this owner
            ds_id = uuid.uuid4()
            encrypted, key_version = encrypt_credentials(self._settings, ds_id, {})
            ds = DataSource(
                id=ds_id,
                tenant_id=tenant_id,
                name=f"沙箱: {safe_name[:60]} ({file_id.hex[:6]})",
                engine_type="duckdb",
                description=f"DuckDB 私有文件沙箱 · TTL {bounded_ttl}h · 明细零出网",
                connection_meta_json={
                    "db_path": str(duckdb_path.resolve()),
                    "schema": schema_name,
                    "default_table": f"{schema_name}.{table_name}",
                    "owner_id": str(user_ctx.user_id),
                    "file_id": str(file_id),
                    "expires_at": expires_at.isoformat(),
                },
                credentials_encrypted=encrypted,
                encryption_key_version=key_version,
                is_read_only=True,
                is_active=True,
                default_timeout_seconds=30,
                max_rows=10000,
                last_tested_at=now,
                last_test_status="ok_readonly",
                created_by=user_ctx.user_id,
            )
            self._session.add(ds)
            await self._session.flush()

            schema_cols = [
                ExcelSchemaColumnSchema(
                    raw=c.raw,
                    clean=c.clean,
                    type=c.sql_type,
                    role=c.role,
                    sample=c.sample,
                )
                for c in parsed.headers
            ]
            uf = UploadedFile(
                id=file_id,
                tenant_id=tenant_id,
                owner_id=user_ctx.user_id,
                datasource_id=ds.id,
                original_filename=safe_name,
                file_ext=ext,
                storage_path=str(raw_path.resolve()),
                duckdb_path=str(duckdb_path.resolve()),
                duckdb_table_name=table_name,
                schema_name=schema_name,
                ttl_hours=bounded_ttl,
                expires_at=expires_at,
                size_bytes=len(content),
                row_count=row_count,
                schema_json=[c.model_dump() for c in schema_cols],
                sha256=sha256,
                status="ready",
            )
            self._session.add(uf)
            await self._session.commit()
        except AppError:
            await self._session.rollback()
            await _compensate_files()
            raise
        except Exception as exc:
            await self._session.rollback()
            await _compensate_files()
            logger.warning("DuckDB file ingest failed: %s", redact_text(str(exc)))
            raise BadRequestError(
                "Failed to ingest uploaded file into DuckDB sandbox",
                code="DUCKDB_INGEST_FAILED",
            ) from exc

        return FileUploadResponse(
            file_id=str(file_id),
            table_name=table_name,
            schema_name=schema_name,
            row_count=row_count,
            columns=schema_cols,
            sample_rows=parsed.sample_rows,
            ttl_hours=bounded_ttl,
            expires_at=expires_at,
            datasource_id=str(ds.id),
            skipped_rows=parsed.skipped_rows,
        )

    async def list_files(self, user_ctx: UserSecurityContext) -> list[UploadedFileItem]:
        stmt = (
            select(UploadedFile)
            .where(
                UploadedFile.tenant_id == user_ctx.effective_tenant_id,
                UploadedFile.status == "ready",
            )
            .order_by(UploadedFile.created_at.desc())
        )
        stmt = stmt.where(UploadedFile.owner_id == user_ctx.user_id)
        rows = (await self._session.execute(stmt)).scalars().all()
        now = utc_now()
        items: list[UploadedFileItem] = []
        for uf in rows:
            if uf.expires_at is not None and uf.expires_at.replace(tzinfo=now.tzinfo) <= now:
                continue
            items.append(
                UploadedFileItem(
                    id=uf.id,
                    original_filename=uf.original_filename,
                    file_ext=uf.file_ext,
                    schema_name=uf.schema_name,
                    table_name=uf.duckdb_table_name,
                    datasource_id=uf.datasource_id,
                    size_bytes=uf.size_bytes,
                    row_count=uf.row_count,
                    ttl_hours=uf.ttl_hours,
                    expires_at=uf.expires_at,
                    status=uf.status,
                    created_at=uf.created_at,
                )
            )
        return items

    async def delete_file(self, file_id: uuid.UUID, user_ctx: UserSecurityContext) -> None:
        uf = (
            await self._session.execute(
                select(UploadedFile).where(
                    UploadedFile.id == file_id,
                    UploadedFile.tenant_id == user_ctx.effective_tenant_id,
                )
            )
        ).scalar_one_or_none()
        if uf is None:
            raise NotFoundError("Uploaded file not found", code="FILE_NOT_FOUND")
        if uf.owner_id != user_ctx.user_id:
            raise ForbiddenError("You do not have access to this file", code="FILE_FORBIDDEN")

        _, raw_failed = await asyncio.to_thread(
            _try_unlink_strict, uf.storage_path, self._storage_root
        )
        _, db_failed = await asyncio.to_thread(
            _try_unlink_strict, uf.duckdb_path, self._storage_root
        )
        if raw_failed or db_failed:
            logger.warning("Failed to unlink sandbox files during delete for file_id=%s", file_id)
            raise BadRequestError(
                "Could not remove sandbox files; please retry",
                code="FILE_DELETE_FAILED",
            )
        if uf.datasource_id is not None:
            ds = (
                await self._session.execute(
                    select(DataSource).where(DataSource.id == uf.datasource_id)
                )
            ).scalar_one_or_none()
            if ds is not None:
                ds.is_active = False
        uf.status = "deleted"
        await self._session.commit()

    async def cleanup_expired_files(
        self, *, tenant_id: uuid.UUID | None = None
    ) -> CleanupExpiredResponse:
        now = utc_now()
        stmt = select(UploadedFile).where(UploadedFile.status == "ready")
        if tenant_id is not None:
            stmt = stmt.where(UploadedFile.tenant_id == tenant_id)
        candidates = list((await self._session.execute(stmt)).scalars().all())
        expired: list[UploadedFile] = []
        for uf in candidates:
            effective_exp = uf.expires_at
            if effective_exp is None:
                effective_exp = uf.created_at + timedelta(hours=max(1, uf.ttl_hours or 24))
            if effective_exp.tzinfo is None:
                effective_exp = effective_exp.replace(tzinfo=now.tzinfo)
            if effective_exp <= now:
                expired.append(uf)

        cleaned_count = 0
        removed_files = 0
        for uf in expired:
            raw_removed, raw_failed = await asyncio.to_thread(
                _try_unlink_strict, uf.storage_path, self._storage_root
            )
            db_removed, db_failed = await asyncio.to_thread(
                _try_unlink_strict, uf.duckdb_path, self._storage_root
            )
            if raw_removed:
                removed_files += 1
            if db_removed:
                removed_files += 1
            if raw_failed or db_failed:
                # Do NOT mark expired if physical file could not be deleted (retry next run)
                logger.warning(
                    "TTL cleanup unlink failed for file_id=%s; keeping status='ready' for retry",
                    uf.id,
                )
                continue
            if uf.datasource_id is not None:
                ds = (
                    await self._session.execute(
                        select(DataSource).where(DataSource.id == uf.datasource_id)
                    )
                ).scalar_one_or_none()
                if ds is not None:
                    ds.is_active = False
            uf.status = "expired"
            cleaned_count += 1
        if cleaned_count > 0:
            await self._session.commit()
        return CleanupExpiredResponse(cleaned_count=cleaned_count, removed_files=removed_files)
