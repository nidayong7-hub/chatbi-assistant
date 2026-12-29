"""Business service for datasource CRUD, AES-256-GCM credential custody, and probing."""

from __future__ import annotations

import json
import uuid
from typing import Any, Literal, cast

from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.crypto import CredentialCipher, DecryptionError
from app.core.errors import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.db.base import utc_now
from app.db.models.datasources import DataSource
from app.modules.datasources.connectors import (
    DEFAULT_PORTS,
    ENGINE_DISPLAY,
    DataSourceConnector,
    build_connector,
    normalize_engine_type,
)
from app.modules.datasources.connectors.mysql import build_mysql_ssl_context
from app.modules.datasources.network import ValidatedTarget, resolve_and_validate_target
from app.modules.datasources.repository import DatasourceRepository
from app.modules.datasources.schemas import (
    CreateDatasourceRequest,
    DatasourceItemResponse,
    DatasourceTestResponse,
    UpdateDatasourceRequest,
)
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.tenants.service import enforce_tenant_quota


def _aad_for(datasource_id: uuid.UUID) -> str:
    return f"datasource:{datasource_id}"


def _build_cipher(settings: Settings) -> CredentialCipher:
    try:
        key = settings.get_credentials_key_bytes()
    except ValueError as exc:
        raise ServiceUnavailableError(
            "CREDENTIALS_MASTER_KEY is not configured on the server",
            code="CRYPTO_NOT_CONFIGURED",
        ) from exc
    return CredentialCipher(key, version=settings.credentials_key_version)


def encrypt_credentials(
    settings: Settings,
    datasource_id: uuid.UUID,
    credentials: dict[str, Any],
) -> tuple[str, str]:
    """Encrypt secret credential dict using AES-256-GCM bound to datasource_id AAD."""
    cipher = _build_cipher(settings)
    plaintext = json.dumps(credentials, ensure_ascii=False)
    envelope = cipher.encrypt(plaintext, aad=_aad_for(datasource_id))
    return envelope, cipher.active_version


def decrypt_credentials(
    settings: Settings,
    ds: DataSource,
) -> dict[str, Any]:
    """Decrypt datasource credentials envelope; raises ServiceUnavailableError on failure."""
    cipher = _build_cipher(settings)
    try:
        raw = cipher.decrypt(ds.credentials_encrypted, aad=_aad_for(ds.id))
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise DecryptionError("Decrypted credential payload must be a JSON object")
        return parsed
    except (DecryptionError, json.JSONDecodeError) as exc:
        raise ServiceUnavailableError(
            "Stored datasource credentials could not be decrypted",
            code="CREDENTIAL_DECRYPT_FAILED",
        ) from exc


def can_access_datasource(ds: DataSource, user_ctx: UserSecurityContext) -> bool:
    """Enforce tenant + ownership isolation for user-scoped DuckDB sandboxes (fail-closed)."""
    if ds.tenant_id != user_ctx.effective_tenant_id:
        return False
    meta = ds.connection_meta_json or {}
    owner_id = meta.get("owner_id")
    if ds.engine_type.lower() == "duckdb":
        if not owner_id:
            return False
        return str(owner_id) == str(user_ctx.user_id)
    if not owner_id:
        return (
            user_ctx.permits("datasources:manage")
            or user_ctx.scopes is None
            or any(scope["source"] == str(ds.id) for scope in user_ctx.scopes.values())
        )
    return str(owner_id) == str(user_ctx.user_id)


def to_datasource_item(ds: DataSource) -> DatasourceItemResponse:
    """Project ORM DataSource into frontend-aligned DatasourceItem (zero secrets)."""
    meta = ds.connection_meta_json or {}
    canonical = ds.engine_type.lower()
    display = ENGINE_DISPLAY.get(
        canonical,
        {
            "engine": ds.engine_type,
            "cat": "oltp",
            "abbr": ds.engine_type[:2].upper(),
            "color": "#475569",
            "bg": "#F1F5F9",
        },
    )
    if canonical == "duckdb":
        host_label = str(meta.get("schema") or "local-sandbox")
    else:
        host = str(meta.get("host") or "")
        port = meta.get("port") or DEFAULT_PORTS.get(canonical, "")
        host_label = f"{host}:{port}" if host and port else host

    latency_val = meta.get("last_latency_ms")
    latency_str = f"{latency_val}ms" if isinstance(latency_val, int) else "—"

    note = ds.description.strip()
    if not note:
        user_label = str(meta.get("username") or "只读账号")
        note = (
            "隔离 DuckDB 文件沙箱 · 仅本地计算"
            if canonical == "duckdb"
            else f"只读账号 {user_label} · AES-256-GCM 加密托管"
        )

    cat = cast(Literal["oltp", "olap", "file", "phase2"], display["cat"])
    status_label: Literal["在线", "运行中", "异步作业"] = "在线" if ds.is_active else "运行中"

    return DatasourceItemResponse(
        id=str(ds.id),
        name=ds.name,
        engine=display["engine"],
        cat=cat,
        phase="一期",
        status=status_label,
        latency=latency_str,
        host=host_label,
        color=display["color"],
        bg=display["bg"],
        abbr=display["abbr"],
        note=note,
        defaultTable=str(meta["default_table"]) if meta.get("default_table") else None,
        is_read_only=ds.is_read_only,
        is_active=ds.is_active,
        allow_unmodeled_query=ds.allow_unmodeled_query,
        default_timeout_seconds=ds.default_timeout_seconds,
        max_rows=ds.max_rows,
        last_tested_at=ds.last_tested_at,
        last_test_status=ds.last_test_status,
        created_at=ds.created_at,
    )


class DatasourceService:
    """Service coordinating datasource CRUD, encryption, and SPI connector probes."""

    def __init__(self, repo: DatasourceRepository, settings: Settings) -> None:
        self._repo = repo
        self._settings = settings

    async def list_datasources(
        self,
        user_ctx: UserSecurityContext,
        *,
        active_only: bool = True,
    ) -> list[DatasourceItemResponse]:
        items = await self._repo.list_all(
            tenant_id=user_ctx.effective_tenant_id,
            active_only=active_only,
        )
        return [to_datasource_item(ds) for ds in items if can_access_datasource(ds, user_ctx)]

    async def get_datasource_orm(
        self,
        datasource_id: uuid.UUID,
        user_ctx: UserSecurityContext,
        *,
        require_active: bool = False,
    ) -> DataSource:
        ds = await self._repo.get_by_id(datasource_id, tenant_id=user_ctx.effective_tenant_id)
        if ds is None:
            raise NotFoundError("Datasource not found", code="DATASOURCE_NOT_FOUND")
        if not can_access_datasource(ds, user_ctx):
            raise ForbiddenError(
                "You do not have access to this datasource",
                code="DATASOURCE_FORBIDDEN",
            )
        if require_active and not ds.is_active:
            raise ForbiddenError(
                "Datasource is inactive and cannot be queried",
                code="DATASOURCE_INACTIVE",
            )
        return ds

    async def get_datasource(
        self,
        datasource_id: uuid.UUID,
        user_ctx: UserSecurityContext,
    ) -> DatasourceItemResponse:
        ds = await self.get_datasource_orm(datasource_id, user_ctx)
        return to_datasource_item(ds)

    def build_connector_for(self, ds: DataSource) -> DataSourceConnector:
        creds = decrypt_credentials(self._settings, ds)
        meta = dict(ds.connection_meta_json or {})
        canonical = ds.engine_type.lower()
        if canonical != "duckdb":
            target = resolve_and_validate_target(
                str(meta.get("host", "")).strip(),
                int(meta.get("port") or DEFAULT_PORTS.get(canonical, 0)),
                allow_private=self._settings.allow_private_datasource_hosts,
            )
            meta["host"] = target.hostname
            meta["pinned_ip"] = target.ip
        return build_connector(
            engine_type=ds.engine_type,
            connection_meta=meta,
            credentials=creds,
            datasource_id=str(ds.id),
            duckdb_allowed_root=self._settings.duckdb_storage_dir,
        )

    def _validate_tls_options(
        self,
        canonical: str,
        *,
        ssl_enabled: bool,
        ssl_mode: str | None,
        ssl_ca: str | None,
    ) -> None:
        if canonical in ("mysql", "starrocks", "doris"):
            build_mysql_ssl_context(use_ssl=ssl_enabled, ssl_mode=ssl_mode, ssl_ca=ssl_ca)
        elif ssl_mode is not None or ssl_ca is not None:
            raise BadRequestError(
                f"Engine '{canonical}' does not support custom ssl_mode/ssl_ca options",
                code="UNSUPPORTED_TLS_OPTION",
            )

    def _validate_network_target(
        self,
        canonical: str,
        *,
        host: str,
        port: int,
        database: str,
    ) -> ValidatedTarget | None:
        if canonical == "duckdb":
            return None
        if not host or not database:
            raise BadRequestError(
                "host and database are required for network datasources",
                code="INVALID_CONFIG",
            )
        return resolve_and_validate_target(
            host,
            port,
            allow_private=self._settings.allow_private_datasource_hosts,
        )

    async def test_inline_connection(
        self,
        payload: CreateDatasourceRequest,
    ) -> DatasourceTestResponse:
        canonical = normalize_engine_type(payload.engine)
        if canonical == "duckdb":
            raise ForbiddenError(
                "Inline DuckDB path probing is disabled; upload files via /files/upload",
                code="DUCKDB_INLINE_PROBE_FORBIDDEN",
            )
        port = payload.port or DEFAULT_PORTS[canonical]
        target = self._validate_network_target(
            canonical,
            host=payload.host.strip(),
            port=port,
            database=payload.database.strip(),
        )
        assert target is not None
        self._validate_tls_options(
            canonical,
            ssl_enabled=payload.ssl,
            ssl_mode=payload.ssl_mode,
            ssl_ca=payload.ssl_ca,
        )
        meta: dict[str, Any] = {
            "host": target.hostname,
            "pinned_ip": target.ip,
            "port": port,
            "database": payload.database.strip(),
            "schema": payload.schema_name,
            "ssl": payload.ssl,
            "ssl_mode": payload.ssl_mode,
            "ssl_ca": payload.ssl_ca,
        }
        creds = {
            "username": payload.username.strip(),
            "password": payload.password,
        }
        connector = build_connector(
            engine_type=canonical,
            connection_meta=meta,
            credentials=creds,
            datasource_id="probe",
            duckdb_allowed_root=self._settings.duckdb_storage_dir,
        )
        res = await connector.test_connection()
        return DatasourceTestResponse(
            ok=res.ok,
            latency_ms=res.latency_ms,
            server_version=res.server_version,
            is_read_only_verified=res.is_read_only_verified,
            error_message=res.error_message,
        )

    async def test_existing_datasource(
        self,
        datasource_id: uuid.UUID,
        user_ctx: UserSecurityContext,
    ) -> DatasourceTestResponse:
        ds = await self.get_datasource_orm(datasource_id, user_ctx)
        meta = dict(ds.connection_meta_json or {})
        canonical = ds.engine_type.lower()
        if canonical != "duckdb":
            self._validate_network_target(
                canonical,
                host=str(meta.get("host", "")).strip(),
                port=int(meta.get("port") or DEFAULT_PORTS.get(canonical, 0)),
                database=str(meta.get("database", "")).strip(),
            )
        connector = self.build_connector_for(ds)
        res = await connector.test_connection()

        ds.last_tested_at = utc_now()
        ds.last_test_status = (
            "ok_readonly"
            if res.ok and res.is_read_only_verified
            else "ok_unverified"
            if res.ok
            else "failed"
        )
        meta["last_latency_ms"] = res.latency_ms
        if res.server_version:
            meta["server_version"] = res.server_version
        ds.connection_meta_json = meta
        await self._repo.commit()

        return DatasourceTestResponse(
            ok=res.ok,
            latency_ms=res.latency_ms,
            server_version=res.server_version,
            is_read_only_verified=res.is_read_only_verified,
            error_message=res.error_message,
        )

    async def create_datasource(
        self,
        payload: CreateDatasourceRequest,
        user_ctx: UserSecurityContext,
    ) -> DatasourceItemResponse:
        canonical = normalize_engine_type(payload.engine)
        if canonical == "duckdb":
            raise ForbiddenError(
                "DuckDB sandboxes must be created via /api/v1/files/upload",
                code="DUCKDB_CREATE_FORBIDDEN",
            )
        tenant_id = user_ctx.effective_tenant_id
        current_ds_count = await self._repo.count_non_sandbox(tenant_id)
        await enforce_tenant_quota(
            self._repo.session,
            tenant_id=tenant_id,
            quota_key="max_datasources",
            current_count=current_ds_count,
        )
        existing = await self._repo.get_by_name(payload.name.strip(), tenant_id=tenant_id)
        if existing is not None:
            raise ConflictError(
                f"Datasource name '{payload.name.strip()}' already exists",
                code="DATASOURCE_EXISTS",
            )
        port = payload.port or DEFAULT_PORTS[canonical]
        target = self._validate_network_target(
            canonical,
            host=payload.host.strip(),
            port=port,
            database=payload.database.strip(),
        )
        assert target is not None
        self._validate_tls_options(
            canonical,
            ssl_enabled=payload.ssl,
            ssl_mode=payload.ssl_mode,
            ssl_ca=payload.ssl_ca,
        )

        # Mandatory read-only verification before persisting an active datasource
        probe = await self.test_inline_connection(payload)
        if not probe.ok or probe.is_read_only_verified is not True:
            raise ForbiddenError(
                "Datasource must pass connectivity and read-only verification before saving",
                code="READ_ONLY_VERIFICATION_FAILED",
            )

        ds_id = uuid.uuid4()
        meta: dict[str, Any] = {
            "host": target.hostname,
            "port": port,
            "database": payload.database.strip(),
            "username": payload.username.strip(),
            "schema": payload.schema_name,
            "ssl": payload.ssl,
            "ssl_mode": payload.ssl_mode,
            "ssl_ca": payload.ssl_ca,
            "last_latency_ms": probe.latency_ms,
        }
        if probe.server_version:
            meta["server_version"] = probe.server_version
        creds = {
            "username": payload.username.strip(),
            "password": payload.password,
        }
        encrypted, key_version = encrypt_credentials(self._settings, ds_id, creds)

        ds = DataSource(
            id=ds_id,
            tenant_id=tenant_id,
            name=payload.name.strip(),
            engine_type=canonical,
            description=payload.description.strip(),
            connection_meta_json=meta,
            credentials_encrypted=encrypted,
            encryption_key_version=key_version,
            is_read_only=True,
            is_active=True,
            allow_unmodeled_query=payload.allow_unmodeled_query,
            default_timeout_seconds=payload.default_timeout_seconds,
            max_rows=payload.max_rows,
            last_tested_at=utc_now(),
            last_test_status="ok_readonly",
            created_by=user_ctx.user_id,
        )
        await self._repo.add(ds)
        try:
            await self._repo.commit()
        except IntegrityError as exc:
            raise ConflictError(
                "Datasource conflicts with an existing record",
                code="DATASOURCE_CONFLICT",
            ) from exc
        await self._repo.refresh(ds)
        return to_datasource_item(ds)

    async def update_datasource(
        self,
        datasource_id: uuid.UUID,
        payload: UpdateDatasourceRequest,
        user_ctx: UserSecurityContext,
    ) -> DatasourceItemResponse:
        ds = await self.get_datasource_orm(datasource_id, user_ctx)
        meta = dict(ds.connection_meta_json or {})
        canonical = ds.engine_type.lower()
        conn_changed = False

        if payload.name is not None:
            new_name = payload.name.strip()
            if new_name != ds.name:
                dup = await self._repo.get_by_name(new_name, tenant_id=user_ctx.effective_tenant_id)
                if dup is not None and dup.id != ds.id:
                    raise ConflictError(
                        f"Datasource name '{new_name}' already exists",
                        code="DATASOURCE_EXISTS",
                    )
                ds.name = new_name

        if payload.host is not None:
            meta["host"] = payload.host.strip()
            conn_changed = True
        if payload.port is not None:
            meta["port"] = payload.port
            conn_changed = True
        schemaless_to_invalidate = []
        if payload.database is not None:
            old_db = str(meta.get("database") or "").strip()
            new_db = payload.database.strip()
            if new_db != old_db:
                schemaless = await self._repo.list_active_schemaless_datasets(ds.id)
                if schemaless and not payload.confirm_database_change:
                    codes = ", ".join(sorted(d.code for d in schemaless)[:5])
                    raise ConflictError(
                        f"Changing database from '{old_db}' to '{new_db}' affects "
                        f"{len(schemaless)} active dataset(s) without an explicit source_schema "
                        f"({codes}). Re-submit with confirm_database_change=true to invalidate "
                        "those bindings.",
                        code="DATABASE_CHANGE_REQUIRES_CONFIRMATION",
                    )
                schemaless_to_invalidate = schemaless
            meta["database"] = new_db
            conn_changed = True
        if payload.schema_name is not None:
            meta["schema"] = payload.schema_name
        if payload.ssl is not None:
            meta["ssl"] = payload.ssl
            conn_changed = True
        if payload.ssl_mode is not None:
            meta["ssl_mode"] = payload.ssl_mode
            conn_changed = True
        if payload.ssl_ca is not None:
            meta["ssl_ca"] = payload.ssl_ca
            conn_changed = True
        if payload.description is not None:
            ds.description = payload.description.strip()
        if payload.allow_unmodeled_query is not None:
            ds.allow_unmodeled_query = payload.allow_unmodeled_query
        if payload.is_active is not None:
            ds.is_active = payload.is_active
        if payload.default_timeout_seconds is not None:
            ds.default_timeout_seconds = payload.default_timeout_seconds
        if payload.max_rows is not None:
            ds.max_rows = payload.max_rows

        current_creds = decrypt_credentials(self._settings, ds)
        if payload.username is not None or payload.password is not None:
            if payload.username is not None:
                current_creds["username"] = payload.username.strip()
                meta["username"] = payload.username.strip()
            if payload.password is not None:
                current_creds["password"] = payload.password
            conn_changed = True

        if conn_changed and canonical != "duckdb":
            port = int(meta.get("port") or DEFAULT_PORTS.get(canonical, 0))
            target = self._validate_network_target(
                canonical,
                host=str(meta.get("host", "")).strip(),
                port=port,
                database=str(meta.get("database", "")).strip(),
            )
            assert target is not None
            meta["host"] = target.hostname
            probe_meta = {**meta, "pinned_ip": target.ip}
            self._validate_tls_options(
                canonical,
                ssl_enabled=bool(meta.get("ssl", False)),
                ssl_mode=meta.get("ssl_mode"),
                ssl_ca=meta.get("ssl_ca"),
            )
            probe_conn = build_connector(
                engine_type=canonical,
                connection_meta=probe_meta,
                credentials=current_creds,
                datasource_id=str(ds.id),
                duckdb_allowed_root=self._settings.duckdb_storage_dir,
            )
            probe = await probe_conn.test_connection()
            if not probe.ok or probe.is_read_only_verified is not True:
                raise ForbiddenError(
                    "Updated datasource configuration must pass read-only verification",
                    code="READ_ONLY_VERIFICATION_FAILED",
                )
            ds.last_tested_at = utc_now()
            ds.last_test_status = "ok_readonly"
            meta["last_latency_ms"] = probe.latency_ms
            if probe.server_version:
                meta["server_version"] = probe.server_version

        if payload.username is not None or payload.password is not None:
            encrypted, key_version = encrypt_credentials(self._settings, ds.id, current_creds)
            ds.credentials_encrypted = encrypted
            ds.encryption_key_version = key_version

        if schemaless_to_invalidate:
            await self._repo.deactivate_datasets(schemaless_to_invalidate)

        ds.connection_meta_json = meta
        await self._repo.commit()
        await self._repo.refresh(ds)
        return to_datasource_item(ds)

    async def delete_datasource(
        self,
        datasource_id: uuid.UUID,
        user_ctx: UserSecurityContext,
    ) -> None:
        ds = await self.get_datasource_orm(datasource_id, user_ctx)
        try:
            await self._repo.delete(ds)
            await self._repo.commit()
        except IntegrityError as exc:
            raise ConflictError(
                "Datasource is referenced by existing datasets and cannot be deleted",
                code="DATASOURCE_IN_USE",
            ) from exc
