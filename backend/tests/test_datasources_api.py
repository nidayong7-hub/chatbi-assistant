"""API tests for /api/v1/datasources CRUD, AES-256-GCM encryption, RBAC, and probing."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, patch

from app.core.config import Settings
from app.db.models.datasources import DataSource
from app.modules.datasources.connectors.base import ConnectionTestResult
from app.modules.datasources.service import decrypt_credentials
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def _login(client: AsyncClient, username: str, password: str) -> str:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


async def test_datasources_crud_and_aes_gcm_encryption(
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    admin_tok = await _login(client, "admin", str(seeded_users["admin"]["password"]))
    viewer_tok = await _login(client, "viewer", str(seeded_users["viewer"]["password"]))
    admin_headers = {"Authorization": f"Bearer {admin_tok}"}
    viewer_headers = {"Authorization": f"Bearer {viewer_tok}"}

    # Unauthenticated rejected
    assert (await client.get("/api/v1/datasources")).status_code == 401

    payload = {
        "name": "核心交易分析库",
        "engine": "PostgreSQL",
        "host": "10.24.8.10",
        "port": 5432,
        "database": "dw_sales",
        "username": "bi_ro_reader",
        "password": "SuperSecretPgPassword!999",
    }

    # SSRF: default allow_private_datasource_hosts=False blocks private/loopback/metadata IPs
    assert (
        await client.post("/api/v1/datasources/test", json=payload, headers=admin_headers)
    ).status_code == 403
    for ssrf_host in ["127.0.0.1", "localhost", "169.254.169.254", "user@evil.com"]:
        r = await client.post(
            "/api/v1/datasources/test",
            json={**payload, "host": ssrf_host},
            headers=admin_headers,
        )
        assert r.status_code in (400, 403)

    # Enable private intranet hosts for remaining CRUD tests (metadata IP MUST still stay blocked)
    test_settings.allow_private_datasource_hosts = True
    assert (
        await client.post(
            "/api/v1/datasources/test",
            json={**payload, "host": "169.254.169.254"},
            headers=admin_headers,
        )
    ).status_code == 403

    # Inline DuckDB probe / create forbidden
    assert (
        await client.post(
            "/api/v1/datasources/test",
            json={**payload, "engine": "DuckDB"},
            headers=admin_headers,
        )
    ).status_code == 403

    # Viewer cannot create or inline-test datasources
    assert (
        await client.post("/api/v1/datasources", json=payload, headers=viewer_headers)
    ).status_code == 403
    assert (
        await client.post("/api/v1/datasources/test", json=payload, headers=viewer_headers)
    ).status_code == 403

    # Admin create MUST fail when read-only verification returns False
    unverified_result = ConnectionTestResult(
        ok=True,
        latency_ms=10,
        server_version="PostgreSQL 16.3",
        is_read_only_verified=False,
    )
    with patch(
        "app.modules.datasources.connectors.postgres.PostgresConnector.test_connection",
        new=AsyncMock(return_value=unverified_result),
    ):
        rej = await client.post("/api/v1/datasources", json=payload, headers=admin_headers)
        assert rej.status_code == 403
        assert rej.json()["code"] == "READ_ONLY_VERIFICATION_FAILED"

    # Admin creates datasource with verified read-only account -> password encrypted at rest
    fake_result = ConnectionTestResult(
        ok=True,
        latency_ms=14,
        server_version="PostgreSQL 16.3",
        is_read_only_verified=True,
    )
    with patch(
        "app.modules.datasources.connectors.postgres.PostgresConnector.test_connection",
        new=AsyncMock(return_value=fake_result),
    ):
        create_resp = await client.post("/api/v1/datasources", json=payload, headers=admin_headers)
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert created["name"] == "核心交易分析库"
    assert created["engine"] == "PostgreSQL"
    assert created["abbr"] == "PG"
    assert created["allow_unmodeled_query"] is True
    url = f"/api/v1/datasources/{created['id']}"
    change = {"allow_unmodeled_query": False}
    assert (await client.patch(url, headers=viewer_headers, json=change)).status_code == 403
    patched = await client.patch(url, headers=admin_headers, json=change)
    assert patched.json()["allow_unmodeled_query"] is False
    assert (await client.get(url, headers=admin_headers)).json()["allow_unmodeled_query"] is False
    assert created["last_test_status"] == "ok_readonly"
    assert "SuperSecretPgPassword!999" not in create_resp.text
    assert "credentials_encrypted" not in created

    # Duplicate name -> 409 Conflict
    dup_resp = await client.post("/api/v1/datasources", json=payload, headers=admin_headers)
    assert dup_resp.status_code == 409

    # Verify DB row stores AES-256-GCM envelope without plaintext password
    ds_id = uuid.UUID(created["id"])
    row = (await db_session.execute(select(DataSource).where(DataSource.id == ds_id))).scalar_one()
    assert "SuperSecretPgPassword!999" not in row.credentials_encrypted
    assert "SuperSecretPgPassword!999" not in str(row.connection_meta_json)
    assert row.credentials_encrypted.startswith(f"{test_settings.credentials_key_version}:")
    decrypted = decrypt_credentials(test_settings, row)
    assert decrypted["password"] == "SuperSecretPgPassword!999"

    # Inline & existing connection test return ok + is_read_only_verified
    with patch(
        "app.modules.datasources.connectors.postgres.PostgresConnector.test_connection",
        new=AsyncMock(return_value=fake_result),
    ):
        t_inline = await client.post(
            "/api/v1/datasources/test", json=payload, headers=admin_headers
        )
        assert t_inline.status_code == 200
        assert t_inline.json()["ok"] is True
        assert t_inline.json()["is_read_only_verified"] is True

        t_exist = await client.post(f"/api/v1/datasources/{ds_id}/test", headers=admin_headers)
        assert t_exist.status_code == 200
        assert t_exist.json()["ok"] is True
        assert t_exist.json()["is_read_only_verified"] is True

    # List & Get
    lst = await client.get("/api/v1/datasources", headers=viewer_headers)
    assert lst.status_code == 200
    assert lst.json() == []  # no registered dataset grant on this source
    assert len((await client.get("/api/v1/datasources", headers=admin_headers)).json()) == 1
    assert "SuperSecretPgPassword!999" not in lst.text

    # Patch updates name & rotates encrypted password (re-verifies read-only)
    with patch(
        "app.modules.datasources.connectors.postgres.PostgresConnector.test_connection",
        new=AsyncMock(return_value=fake_result),
    ):
        patch_resp = await client.patch(
            f"/api/v1/datasources/{ds_id}",
            json={"name": "核心交易分析库 V2", "password": "RotatedPassword!888"},
            headers=admin_headers,
        )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["name"] == "核心交易分析库 V2"
    await db_session.refresh(row)
    assert decrypt_credentials(test_settings, row)["password"] == "RotatedPassword!888"

    # Delete
    del_resp = await client.delete(f"/api/v1/datasources/{ds_id}", headers=admin_headers)
    assert del_resp.status_code == 200
    assert del_resp.json()["ok"] is True
    assert (
        await client.get(f"/api/v1/datasources/{ds_id}", headers=admin_headers)
    ).status_code == 404


async def test_update_datasource_database_guards_schemaless_datasets(
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    from app.db.models.semantic import Dataset, Domain

    test_settings.allow_private_datasource_hosts = True
    admin_tok = await _login(client, "admin", str(seeded_users["admin"]["password"]))
    admin_h = {"Authorization": f"Bearer {admin_tok}"}

    fake_ok = ConnectionTestResult(
        ok=True, latency_ms=10, server_version="PostgreSQL 16", is_read_only_verified=True
    )
    with patch(
        "app.modules.datasources.connectors.postgres.PostgresConnector.test_connection",
        new=AsyncMock(return_value=fake_ok),
    ):
        resp = await client.post(
            "/api/v1/datasources",
            json={
                "name": "dw_switch_test",
                "engine": "PostgreSQL",
                "host": "10.24.8.10",
                "port": 5432,
                "database": "dw_v1",
                "username": "ro",
                "password": "StrongPassword!1",
            },
            headers=admin_h,
        )
    assert resp.status_code == 201
    ds_id = uuid.UUID(resp.json()["id"])

    domain = (await db_session.execute(select(Domain).where(Domain.code == "sales"))).scalar_one()
    schemaless = Dataset(
        domain_id=domain.id,
        datasource_id=ds_id,
        code="legacy_orders",
        name="Legacy Orders",
        source_schema=None,
        source_table="orders",
        is_active=True,
    )
    qualified = Dataset(
        domain_id=domain.id,
        datasource_id=ds_id,
        code="explicit_orders",
        name="Explicit Orders",
        source_schema="dw_sales",
        source_table="orders",
        is_active=True,
    )
    db_session.add_all([schemaless, qualified])
    await db_session.commit()

    # Changing database WITHOUT confirmation MUST fail with 409
    blocked = await client.patch(
        f"/api/v1/datasources/{ds_id}",
        json={"database": "dw_v2"},
        headers=admin_h,
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "DATABASE_CHANGE_REQUIRES_CONFIRMATION"

    # Changing database WITH confirm_database_change=True invalidates schema-less dataset only
    with patch(
        "app.modules.datasources.connectors.postgres.PostgresConnector.test_connection",
        new=AsyncMock(return_value=fake_ok),
    ):
        confirmed = await client.patch(
            f"/api/v1/datasources/{ds_id}",
            json={"database": "dw_v2", "confirm_database_change": True},
            headers=admin_h,
        )
    assert confirmed.status_code == 200
    await db_session.refresh(schemaless)
    await db_session.refresh(qualified)
    assert schemaless.is_active is False
    assert qualified.is_active is True
