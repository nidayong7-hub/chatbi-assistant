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


@pytest.mark.asyncio
async def test_change_password_validation_and_session_revocation(
    client: AsyncClient,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    viewer = seeded_users["viewer"]
    old_pw = str(viewer["password"])
    new_pw = "NewStrong!2027"

    # Unauthenticated call rejected
    unauth = await client.post(
        "/api/v1/auth/change-password",
        json={"current_password": old_pw, "new_password": new_pw},
    )
    assert unauth.status_code == 401

    # Simulate two concurrent sessions for the same user (Device A & Device B)
    login_a = await client.post(
        "/api/v1/auth/login",
        json={"username": viewer["username"], "password": old_pw},
    )
    assert login_a.status_code == 200
    token_a = login_a.json()["access_token"]
    refresh_a = login_a.cookies.get(test_settings.refresh_cookie_name)
    assert refresh_a is not None

    login_b = await client.post(
        "/api/v1/auth/login",
        json={"username": viewer["username"], "password": old_pw},
    )
    assert login_b.status_code == 200
    token_b = login_b.json()["access_token"]
    refresh_b = login_b.cookies.get(test_settings.refresh_cookie_name)
    assert refresh_b is not None

    # Extra forbidden field rejected (extra="forbid")
    extra_resp = await client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"current_password": old_pw, "new_password": new_pw, "user_id": "other"},
    )
    assert extra_resp.status_code == 422

    # Weak/short new password rejected
    weak_resp = await client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"current_password": old_pw, "new_password": "short"},
    )
    assert weak_resp.status_code == 422

    digits_only = await client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"current_password": old_pw, "new_password": "1234567890"},
    )
    assert digits_only.status_code == 422

    # Wrong current password rejected with RFC 7807 401
    wrong_cur = await client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"current_password": "Incorrect!Password", "new_password": new_pw},
    )
    assert wrong_cur.status_code == 401
    assert wrong_cur.headers["content-type"].startswith("application/problem+json")
    assert wrong_cur.json()["code"] == "INVALID_CURRENT_PASSWORD"

    # Reusing current password rejected with RFC 7807 400
    same_pw = await client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"current_password": old_pw, "new_password": old_pw},
    )
    assert same_pw.status_code == 400
    assert same_pw.headers["content-type"].startswith("application/problem+json")
    assert same_pw.json()["code"] == "PASSWORD_UNCHANGED"

    # Valid password change succeeds and rotates current session
    ok_resp = await client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"current_password": old_pw, "new_password": new_pw},
    )
    assert ok_resp.status_code == 200
    ok_body = ok_resp.json()
    new_token = ok_body["access_token"]
    new_refresh = ok_resp.cookies.get(test_settings.refresh_cookie_name)
    assert new_refresh is not None
    assert new_refresh != refresh_a
    assert new_refresh != refresh_b
    assert old_pw not in ok_resp.text
    assert new_pw not in ok_resp.text
    assert old_pw not in caplog.text
    assert new_pw not in caplog.text
    assert "httponly" in ok_resp.headers["set-cookie"].lower()

    # Old access tokens (both caller Device A and other Device B) are immediately 401
    for stale_tok in (token_a, token_b):
        stale_me = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {stale_tok}"},
        )
        assert stale_me.status_code == 401
        assert stale_me.json()["code"] == "SESSION_REVOKED"

    # Newly issued access token and refresh cookie keep the current caller signed in
    fresh_me = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {new_token}"},
    )
    assert fresh_me.status_code == 200

    client.cookies.set(
        test_settings.refresh_cookie_name,
        new_refresh,
        path=test_settings.refresh_cookie_path,
    )
    fresh_ref = await client.post("/api/v1/auth/refresh")
    assert fresh_ref.status_code == 200

    # Old refresh cookies are revoked (replaying them triggers reuse detection -> 401)
    for stale_ref in (refresh_a, refresh_b):
        client.cookies.set(
            test_settings.refresh_cookie_name,
            stale_ref,
            path=test_settings.refresh_cookie_path,
        )
        stale_ref_resp = await client.post("/api/v1/auth/refresh")
        assert stale_ref_resp.status_code == 401
        assert stale_ref_resp.json()["code"] == "REFRESH_TOKEN_REUSED"

    # Old password can no longer log in; new password can log in
    old_login = await client.post(
        "/api/v1/auth/login",
        json={"username": viewer["username"], "password": old_pw},
    )
    assert old_login.status_code == 401
    new_login = await client.post(
        "/api/v1/auth/login",
        json={"username": viewer["username"], "password": new_pw},
    )
    assert new_login.status_code == 200


@pytest.mark.asyncio
async def test_me_permissions_multi_role_redaction_and_missing_attr(
    client: AsyncClient,
    db_session,  # type: ignore[no-untyped-def]
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    from app.core.crypto import CredentialCipher
    from app.core.security import hash_password
    from app.db.models import (
        CLSPolicy,
        Dataset,
        DataSource,
        Domain,
        DomainPermission,
        RLSPolicy,
        Role,
        User,
        UserRole,
    )
    from sqlalchemy import select

    # Fetch existing sales domain and viewer role
    sales_dom = (
        await db_session.execute(select(Domain).where(Domain.code == "sales"))
    ).scalar_one()
    viewer_role = (await db_session.execute(select(Role).where(Role.name == "viewer"))).scalar_one()
    analyst_role = (
        await db_session.execute(select(Role).where(Role.name == "analyst"))
    ).scalar_one()

    # Create a secret finance domain unauthorized for viewer
    secret_dom = Domain(code="finance_secret", name="Secret Finance", egress_dlp_level="L3")
    ds_conn = DataSource(
        name="demo_pg",
        engine_type="postgresql",
        connection_meta_json={"host": "127.0.0.1", "database": "demo"},
        credentials_encrypted=CredentialCipher(test_settings.get_credentials_key_bytes()).encrypt(
            '{"password": "pw"}'
        ),
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    db_session.add_all([secret_dom, ds_conn])
    await db_session.flush()

    sales_ds = Dataset(
        domain_id=sales_dom.id,
        datasource_id=ds_conn.id,
        code="dws_sales_orders",
        name="销售订单表",
        source_schema="public",
        source_table="secret_phys_orders_tbl",
        columns_json=[{"name": "region"}, {"name": "customer_phone"}, {"name": "cost_amt"}],
        is_active=True,
    )
    secret_ds = Dataset(
        domain_id=secret_dom.id,
        datasource_id=ds_conn.id,
        code="dws_fin_pnl",
        name="财务利润表",
        source_schema="fin",
        source_table="pnl_table",
        columns_json=[{"name": "profit"}],
        is_active=True,
    )
    db_session.add_all([sales_ds, secret_ds])
    await db_session.flush()

    # Another user missing the 'region' attribute
    no_attr_user = User(
        email="noattr@example.com",
        username="viewer_no_region",
        display_name="无大区查看员",
        password_hash=hash_password("NoAttr!2026"),
        is_active=True,
        attributes_json={"dept": "finance"},
    )
    db_session.add(no_attr_user)
    await db_session.flush()
    db_session.add(UserRole(user_id=no_attr_user.id, role_id=viewer_role.id))

    # Policies: RLS with bypass_roles, CLS for all (partial mask), CLS for viewer (deny),
    # and a CLS rule strictly for analyst role (must NOT leak to viewer!)
    rls_policy = RLSPolicy(
        dataset_id=sales_ds.id,
        name="销售大区隔离内部策略",
        subject_type="all",
        subject_id=None,
        predicate_json={
            "column": "region_code_internal",
            "op": "in",
            "attr_key": "region",
            "bypass_roles": ["admin"],
        },
        priority=10,
        is_active=True,
    )
    cls_phone = CLSPolicy(
        dataset_id=sales_ds.id,
        column_name="customer_phone",
        subject_type="all",
        subject_id=None,
        action="mask_partial",
        mask_config_json={"prefix": 3, "suffix": 4, "mask": "****"},
        is_active=True,
    )
    cls_cost_viewer_deny = CLSPolicy(
        dataset_id=sales_ds.id,
        column_name="cost_amt",
        subject_type="role",
        subject_id=viewer_role.id,
        action="deny",
        mask_config_json={},
        is_active=True,
    )
    cls_analyst_only = CLSPolicy(
        dataset_id=sales_ds.id,
        column_name="internal_margin_secret",
        subject_type="role",
        subject_id=analyst_role.id,
        action="mask_hash",
        mask_config_json={},
        is_active=True,
    )
    # Give analyst access to finance_secret too for multi-role verification
    db_session.add_all(
        [
            rls_policy,
            cls_phone,
            cls_cost_viewer_deny,
            cls_analyst_only,
            DomainPermission(
                domain_id=secret_dom.id,
                subject_type="role",
                subject_id=analyst_role.id,
                permission="read",
            ),
        ]
    )
    await db_session.commit()

    # Unauthenticated rejected
    assert (await client.get("/api/v1/auth/me/permissions")).status_code == 401

    # 1) Viewer WITH region=['east']
    v_login = await client.post(
        "/api/v1/auth/login",
        json={
            "username": seeded_users["viewer"]["username"],
            "password": seeded_users["viewer"]["password"],
        },
    )
    v_tok = v_login.json()["access_token"]
    v_perm_resp = await client.get(
        "/api/v1/auth/me/permissions",
        headers={"Authorization": f"Bearer {v_tok}"},
    )
    assert v_perm_resp.status_code == 200
    v_text = v_perm_resp.text
    v_body = v_perm_resp.json()

    assert v_body["is_admin"] is False
    assert [d["code"] for d in v_body["domains"]] == ["sales"]
    # Must NOT leak unauthorized domains, other roles' policies, internal IDs, or raw SQL templates
    assert "finance_secret" not in v_text
    assert "dws_fin_pnl" not in v_text
    assert "internal_margin_secret" not in v_text
    assert "secret_phys_orders_tbl" not in v_text
    assert "region_code_internal" not in v_text
    assert str(rls_policy.id) not in v_text
    assert str(cls_phone.id) not in v_text
    assert "predicate_json" not in v_text
    assert "bypass_roles" not in v_text
    assert "mask_config_json" not in v_text
    assert "SELECT" not in v_text.upper()

    v_ds = v_body["domains"][0]["datasets"][0]
    assert v_ds["row_scope_status"] == "filtered"
    assert v_ds["has_missing_rls_attr"] is False
    assert any("east" in s for s in v_ds["row_scope_summaries"])
    masked_map = {c["column_name"]: c["action"] for c in v_ds["masked_columns"]}
    assert masked_map == {"customer_phone": "mask_partial", "cost_amt": "deny"}

    # 2) Viewer MISSING region attribute -> fail-closed warning
    na_login = await client.post(
        "/api/v1/auth/login",
        json={"username": "viewer_no_region", "password": "NoAttr!2026"},
    )
    na_tok = na_login.json()["access_token"]
    na_resp = await client.get(
        "/api/v1/auth/me/permissions",
        headers={"Authorization": f"Bearer {na_tok}"},
    )
    assert na_resp.status_code == 200
    na_body = na_resp.json()
    na_ds = na_body["domains"][0]["datasets"][0]
    assert na_ds["row_scope_status"] == "restricted_missing_attr"
    assert na_ds["has_missing_rls_attr"] is True
    assert any("region" in s for s in na_ds["row_scope_summaries"])
    assert any("销售订单表" in w for w in na_body["summary_warnings"])

    # 3) Admin sees all active domains and bypassed RLS
    a_login = await client.post(
        "/api/v1/auth/login",
        json={
            "username": seeded_users["admin"]["username"],
            "password": seeded_users["admin"]["password"],
        },
    )
    a_tok = a_login.json()["access_token"]
    a_resp = await client.get(
        "/api/v1/auth/me/permissions",
        headers={"Authorization": f"Bearer {a_tok}"},
    )
    assert a_resp.status_code == 200
    a_body = a_resp.json()
    assert a_body["is_admin"] is True
    assert {d["code"] for d in a_body["domains"]} == {"sales", "finance_secret"}
    assert all(d["access"] == "admin" for d in a_body["domains"])
    sales_item = next(d for d in a_body["domains"] if d["code"] == "sales")
    assert sales_item["datasets"][0]["row_scope_status"] == "unrestricted"
