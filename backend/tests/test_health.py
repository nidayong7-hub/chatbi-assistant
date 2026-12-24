"""Tests for /health, /ready, X-Request-ID middleware, and RFC 7807 error format."""

from __future__ import annotations

import pytest
from app.core.config import Settings
from app.db.models import Base
from app.main import REQUEST_ID_HEADER, create_app
from httpx import ASGITransport, AsyncClient


@pytest.mark.asyncio
async def test_health_returns_ok_and_request_id(client: AsyncClient) -> None:
    resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "service": "chatbi-assistant"}
    assert REQUEST_ID_HEADER in resp.headers
    assert len(resp.headers[REQUEST_ID_HEADER]) > 0


@pytest.mark.asyncio
async def test_request_id_propagates_from_caller(client: AsyncClient) -> None:
    resp = await client.get("/health", headers={REQUEST_ID_HEADER: "custom-req-42"})
    assert resp.status_code == 200
    assert resp.headers[REQUEST_ID_HEADER] == "custom-req-42"


@pytest.mark.asyncio
async def test_404_and_422_use_rfc7807_schema(client: AsyncClient) -> None:
    r404 = await client.get("/api/v1/does-not-exist", headers={REQUEST_ID_HEADER: "req-404"})
    assert r404.status_code == 404
    assert r404.headers["content-type"].startswith("application/problem+json")
    assert r404.json() == {
        "code": "NOT_FOUND",
        "detail": "Not Found",
        "request_id": "req-404",
    }

    r422 = await client.post(
        "/api/v1/auth/login",
        json={"username": "only-username"},
        headers={REQUEST_ID_HEADER: "req-422"},
    )
    assert r422.status_code == 422
    assert r422.headers["content-type"].startswith("application/problem+json")
    body = r422.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["request_id"] == "req-422"
    assert "detail" in body


@pytest.mark.asyncio
async def test_unhandled_exception_returns_sanitized_500() -> None:
    settings = Settings(app_env="test", database_url="sqlite+aiosqlite:///:memory:")
    app = create_app(settings)

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("sensitive internal stack secret")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        resp = await ac.get("/boom", headers={REQUEST_ID_HEADER: "req-500"})

    assert resp.status_code == 500
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.json() == {
        "code": "INTERNAL_ERROR",
        "detail": "An unexpected internal error occurred.",
        "request_id": "req-500",
    }


def test_all_expected_tables_registered_in_metadata() -> None:
    expected_tables = {
        "datasources",
        "uploaded_files",
        "domains",
        "datasets",
        "metrics",
        "dimensions",
        "business_rules",
        "golden_sqls",
        "users",
        "roles",
        "user_roles",
        "refresh_tokens",
        "domain_permissions",
        "rls_policies",
        "cls_policies",
        "chat_sessions",
        "chat_messages",
        "query_traces",
        "llm_egress_audits",
        "user_feedbacks",
        "eval_datasets",
        "eval_cases",
        "eval_runs",
        "eval_run_items",
    }
    assert expected_tables.issubset(set(Base.metadata.tables.keys()))
