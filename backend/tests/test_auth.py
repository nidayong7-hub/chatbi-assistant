"""Integration tests for /api/v1/auth, RBAC, token rotation, and secret redaction."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from app.core.config import Settings
from app.core.logging import SensitiveDataFilter, redact_text
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_login_sets_httponly_cookie_and_me_returns_abac_attrs(
    client: AsyncClient,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    viewer = seeded_users["viewer"]
    plain_password = str(viewer["password"])

    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": viewer["username"], "password": plain_password},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == test_settings.access_token_expire_minutes * 60
    assert "password" not in body["user"]
    assert "password_hash" not in body["user"]
    assert plain_password not in resp.text

    set_cookie = resp.headers["set-cookie"]
    assert f"{test_settings.refresh_cookie_name}=" in set_cookie
    assert "httponly" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()
    assert "path=/api/v1/auth" in set_cookie.lower()

    # Ensure zero plaintext password leaked into logs
    assert plain_password not in caplog.text

    access_token = body["access_token"]
    me_resp = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert me_resp.status_code == 200
    me_body = me_resp.json()
    assert me_body["username"] == "viewer"
    assert me_body["roles"] == ["viewer"]
    assert me_body["attributes_json"] == {"region": ["east"], "dept": "sales"}
    assert "password_hash" not in me_body


@pytest.mark.asyncio
async def test_login_rejects_wrong_password_and_inactive_user(
    client: AsyncClient,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    bad = await client.post(
        "/api/v1/auth/login",
        json={"username": "viewer", "password": "wrong-password"},
    )
    assert bad.status_code == 401
    assert bad.json()["code"] == "INVALID_CREDENTIALS"
    assert "request_id" in bad.json()

    disabled = seeded_users["disabled"]
    dis_resp = await client.post(
        "/api/v1/auth/login",
        json={"username": disabled["username"], "password": disabled["password"]},
    )
    assert dis_resp.status_code == 401
    assert dis_resp.json()["code"] == "ACCOUNT_DISABLED"


@pytest.mark.asyncio
async def test_refresh_rotates_cookie_and_detects_reuse(
    client: AsyncClient,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    admin = seeded_users["admin"]
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"username": admin["email"], "password": admin["password"]},
    )
    assert login_resp.status_code == 200
    old_refresh = login_resp.cookies.get(test_settings.refresh_cookie_name)
    assert old_refresh is not None

    # First refresh succeeds and rotates cookie
    client.cookies.set(
        test_settings.refresh_cookie_name,
        old_refresh,
        path=test_settings.refresh_cookie_path,
    )
    ref_resp = await client.post("/api/v1/auth/refresh")
    assert ref_resp.status_code == 200
    new_refresh = ref_resp.cookies.get(test_settings.refresh_cookie_name)
    assert new_refresh is not None
    assert new_refresh != old_refresh

    # Replaying old revoked refresh token fails and revokes all active tokens
    client.cookies.set(
        test_settings.refresh_cookie_name,
        old_refresh,
        path=test_settings.refresh_cookie_path,
    )
    replay = await client.post("/api/v1/auth/refresh")
    assert replay.status_code == 401
    assert replay.json()["code"] == "REFRESH_TOKEN_REUSED"

    # The rotated token was also revoked by reuse detection
    client.cookies.set(
        test_settings.refresh_cookie_name,
        new_refresh,
        path=test_settings.refresh_cookie_path,
    )
    after_replay = await client.post("/api/v1/auth/refresh")
    assert after_replay.status_code == 401


@pytest.mark.asyncio
async def test_logout_revokes_token_and_clears_cookie(
    client: AsyncClient,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    viewer = seeded_users["viewer"]
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"username": viewer["username"], "password": viewer["password"]},
    )
    cookie_val = login_resp.cookies.get(test_settings.refresh_cookie_name)
    assert cookie_val is not None

    client.cookies.set(
        test_settings.refresh_cookie_name,
        cookie_val,
        path=test_settings.refresh_cookie_path,
    )
    out_resp = await client.post("/api/v1/auth/logout")
    assert out_resp.status_code == 200
    assert out_resp.json() == {"ok": True}
    assert "max-age=0" in out_resp.headers["set-cookie"].lower()

    client.cookies.set(
        test_settings.refresh_cookie_name,
        cookie_val,
        path=test_settings.refresh_cookie_path,
    )
    after_logout = await client.post("/api/v1/auth/refresh")
    assert after_logout.status_code == 401


@pytest.mark.asyncio
async def test_invalid_expired_and_query_tokens_rejected(
    client: AsyncClient,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    # Missing token
    r_missing = await client.get("/api/v1/auth/me")
    assert r_missing.status_code == 401
    assert r_missing.json()["code"] == "MISSING_TOKEN"

    # URL query token forbidden even if Authorization header is also provided
    r_query = await client.get("/api/v1/auth/me?access_token=should-never-be-accepted")
    assert r_query.status_code == 401
    assert r_query.json()["code"] == "QUERY_TOKEN_FORBIDDEN"

    # Invalid JWT
    r_bad = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer not-a-real-jwt"},
    )
    assert r_bad.status_code == 401
    assert r_bad.json()["code"] == "INVALID_TOKEN"

    # Expired JWT
    now = datetime.now(tz=UTC)
    expired_jwt = jwt.encode(
        {
            "sub": str(seeded_users["viewer"]["id"]),
            "type": "access",
            "roles": ["viewer"],
            "jti": "expired-jti",
            "iat": int((now - timedelta(hours=2)).timestamp()),
            "exp": int((now - timedelta(hours=1)).timestamp()),
        },
        test_settings.jwt_secret_key,
        algorithm=test_settings.jwt_algorithm,
    )
    r_exp = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {expired_jwt}"},
    )
    assert r_exp.status_code == 401
    assert r_exp.json()["code"] == "TOKEN_EXPIRED"


@pytest.mark.asyncio
async def test_rbac_role_enforcement(
    client: AsyncClient,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    viewer_login = await client.post(
        "/api/v1/auth/login",
        json={
            "username": seeded_users["viewer"]["username"],
            "password": seeded_users["viewer"]["password"],
        },
    )
    viewer_token = viewer_login.json()["access_token"]

    denied = await client.get(
        "/api/v1/_test/admin-only",
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    assert denied.status_code == 403
    assert denied.json()["code"] == "INSUFFICIENT_ROLE"

    admin_login = await client.post(
        "/api/v1/auth/login",
        json={
            "username": seeded_users["admin"]["username"],
            "password": seeded_users["admin"]["password"],
        },
    )
    admin_token = admin_login.json()["access_token"]

    allowed = await client.get(
        "/api/v1/_test/admin-only",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert allowed.status_code == 200
    assert allowed.json()["roles"] == ["admin"]


def test_log_redaction_scrubs_secrets_and_dsns() -> None:
    raw = (
        "connecting to postgresql+asyncpg://chatbi:UltraSecret99@db.internal:5432/chatbi "
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig "
        "password='my-raw-password' api_key=sk-1234567890abcdefghij"
    )
    scrubbed = redact_text(raw)
    assert "UltraSecret99" not in scrubbed
    assert "eyJhbGciOiJIUzI1NiJ9" not in scrubbed
    assert "my-raw-password" not in scrubbed
    assert "sk-1234567890abcdefghij" not in scrubbed
    assert "[REDACTED]" in scrubbed

    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="login password=%s",
        args=("TopSecret!",),
        exc_info=None,
    )
    SensitiveDataFilter().filter(record)
    assert "TopSecret!" not in record.getMessage()
