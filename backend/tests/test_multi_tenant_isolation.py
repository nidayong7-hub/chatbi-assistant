"""End-to-end multi-tenant isolation, Access V2, Dashboards, Catalog, Embedding, security,
and Alembic 0011 -> 0012 migration tests."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from app.core.config import Settings
from app.core.logging import set_tenant_id
from app.core.security import create_access_token, hash_password
from app.db.models import (
    DEFAULT_TENANT_ID,
    AccessChange,
    AccessState,
    ChatMessage,
    ChatSession,
    Dashboard,
    DashboardCard,
    Dataset,
    DataSource,
    Dimension,
    DimensionValueEntry,
    Domain,
    LLMEgressAudit,
    Metric,
    QueryTrace,
    Role,
    SemanticEmbedding,
    SemanticEmbeddingProfile,
    TableCatalogEntry,
    Tenant,
    UploadedFile,
    User,
    UserRole,
)
from app.modules.audit.projection import can_view_dev_trace
from app.modules.dashboards.cache import digest, handoffs, options, snapshot
from app.modules.datasources.connectors.base import ColumnMeta, TableMeta
from app.modules.datasources.service import decrypt_credentials, encrypt_credentials
from app.modules.governance.repository import GovernanceRepository
from app.modules.governance.schemas import GovernanceUserCreate, GovernanceUserUpdate
from app.modules.governance.service import GovernanceService
from app.modules.llm_gateway.gateway import LLMGateway
from app.modules.llm_gateway.providers import LLMRequest, LLMResponse
from app.modules.nl2sql.entities import indexed_terms, mask_messages
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle
from app.modules.nl2sql.table_catalog_retrieval import run_stage1_catalog_retrieval
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.semantic.catalog import list_table_catalog_entries, sync_table_catalog
from app.modules.semantic.embeddings.config import EmbeddingProfile
from app.modules.semantic.embeddings.indexer import (
    SemanticEmbeddingIndexer,
    get_embedding_index_status,
)
from app.modules.semantic.retrieval import hybrid_search
from app.modules.semantic.schemas import SemanticSearchRequest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def _login(client: AsyncClient, username: str, password: str) -> tuple[str, dict[str, Any]]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return str(body["access_token"]), body


def _auth(token: str, tenant_id: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if tenant_id is not None:
        headers["X-Tenant-Id"] = tenant_id
    return headers


async def _seed_platform_roles_and_super_admin(
    db_session: AsyncSession,
) -> dict[str, Any]:
    roles: dict[str, Role] = {}
    for name, scope in (
        ("super_admin", "platform"),
        ("admin", "tenant"),
        ("analyst", "tenant"),
        ("viewer", "tenant"),
        ("developer", "tenant"),
    ):
        existing = (
            await db_session.execute(select(Role).where(Role.name == name))
        ).scalar_one_or_none()
        if existing is None:
            existing = Role(name=name, description=name, scope=scope, is_system=True)
            db_session.add(existing)
            await db_session.flush()
        else:
            existing.scope = scope
        roles[name] = existing

    sa_user = User(
        tenant_id=DEFAULT_TENANT_ID,
        username="platform_root",
        email="root@platform.local",
        display_name="Platform Super Admin",
        password_hash=hash_password("SuperPass!2026"),
        is_active=True,
        attributes_json={},
    )
    db_session.add(sa_user)
    await db_session.flush()
    db_session.add(UserRole(user_id=sa_user.id, role_id=roles["super_admin"].id))
    await db_session.commit()
    return {"roles": roles, "super_admin": sa_user}


class _FakeConnector:
    def __init__(self, tables: list[TableMeta]) -> None:
        self._tables = tables

    async def list_tables(self, *, include_columns: bool = True) -> list[TableMeta]:
        return self._tables


class _FakeEmbeddingProvider:
    def __init__(self, dim: int = 4) -> None:
        self.profile = EmbeddingProfile(
            provider="local_openai",
            endpoint_url="http://127.0.0.1:1/embed",
            model_name="fake-emb",
            model_version="v1",
            dimension=dim,
            send_dimensions_param=False,
            allow_external=False,
            is_external_endpoint=False,
            timeout_seconds=5.0,
            batch_size=16,
            max_retries=0,
            api_key_source="none",
        )

    async def embed_texts(
        self, texts: list[str], *, content_kind: str = "schema", no_egress: bool = False
    ) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            vec = [0.1] * self.profile.dimension
            if "绝密" in t or "alpha" in t.lower():
                vec[0] = 0.99
            else:
                vec[1] = 0.99
            out.append(vec)
        return out


class _StubLLMProvider:
    name = "stub_llm"

    async def complete(self, req: LLMRequest) -> LLMResponse:
        return LLMResponse(
            provider=self.name,
            model=req.model,
            content="ok summary",
            prompt_tokens=10,
            completion_tokens=5,
            latency_ms=12,
        )


@pytest.mark.asyncio
async def test_platform_tenant_lifecycle_super_admin_guard_and_m3_l3(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    meta = await _seed_platform_roles_and_super_admin(db_session)
    sa_id = meta["super_admin"].id

    # Tenant admin is forbidden from /api/v1/platform/tenants
    tenant_admin_tok, tenant_admin_login = await _login(client, "admin", "AdminPass!2026")
    assert tenant_admin_login["user"]["tenant_code"] == "default"
    assert tenant_admin_login["user"]["is_super_admin"] is False
    forbidden = await client.get("/api/v1/platform/tenants", headers=_auth(tenant_admin_tok))
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "SUPER_ADMIN_REQUIRED"

    # Platform super_admin logs in without tenant code and creates tenant 'acme'
    sa_tok, sa_login = await _login(client, "platform_root", "SuperPass!2026")
    assert sa_login["user"]["is_super_admin"] is True
    assert "platform:manage_tenants" in sa_login["user"]["capabilities"]

    create_resp = await client.post(
        "/api/v1/platform/tenants",
        headers=_auth(sa_tok),
        json={
            "code": "acme",
            "name": "Acme Corp",
            "plan": "enterprise",
            "quota_json": {"max_users": 2, "max_datasources": 2, "max_files": 1},
            "initial_admin": {
                "username": "acme_admin",
                "email": "admin@acme.example.com",
                "display_name": "Acme Admin",
                "password": "AcmePass!2026",
            },
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    acme_id = created["tenant"]["id"]
    assert created["tenant"]["code"] == "acme"
    assert created["tenant"]["user_count"] == 1

    # Duplicate tenant code returns 409
    dup_code = await client.post(
        "/api/v1/platform/tenants",
        headers=_auth(sa_tok),
        json={
            "code": "acme",
            "name": "Duplicate Acme",
            "initial_admin": {
                "username": "other_admin",
                "email": "other@acme.example.com",
                "display_name": "Other",
                "password": "AcmePass!2026",
            },
        },
    )
    assert dup_code.status_code == 409
    assert dup_code.json()["code"] == "TENANT_CODE_CONFLICT"

    # M-3: Even super_admin cannot assign platform role 'super_admin' while acting in tenant B
    # (HTTP legacy /governance write routes return ACCESS_V2_REQUIRED under PR #18; verify both
    # the Access V2 HTTP route AND GovernanceService defense-in-depth directly.)
    legacy_write = await client.post(
        "/api/v1/governance/users",
        headers=_auth(sa_tok, tenant_id=acme_id),
        json={
            "username": "illegal_sa",
            "email": "illegal_sa@acme.example.com",
            "display_name": "Illegal SA",
            "password": "AcmePass!2026",
            "roles": ["super_admin"],
        },
    )
    assert legacy_write.status_code == 403
    assert legacy_write.json()["code"] == "ACCESS_V2_REQUIRED"

    v2_sa_in_acme = await client.put(
        "/api/v1/access",
        headers=_auth(sa_tok, tenant_id=acme_id),
        json={
            "revision": 0,
            "account": {
                "username": "illegal_sa",
                "display_name": "Illegal SA",
                "email": "illegal_sa@acme.example.com",
                "password": "AcmePass!2026",
                "roles": ["super_admin"],
                "active": True,
            },
        },
    )
    assert v2_sa_in_acme.status_code == 403
    assert v2_sa_in_acme.json()["code"] == "PLATFORM_ROLE_FORBIDDEN"

    # M-3: GovernanceService also enforces PLATFORM_ROLE_FORBIDDEN & LAST_SUPER_ADMIN_PROTECTION
    from app.core.errors import ConflictError, ForbiddenError

    gov_svc = GovernanceService(GovernanceRepository(db_session))
    sa_ctx_default = UserSecurityContext(
        user_id=sa_id,
        tenant_id=DEFAULT_TENANT_ID,
        acting_tenant_id=DEFAULT_TENANT_ID,
        username="platform_root",
        email="root@platform.local",
        roles=["super_admin"],
    )
    sa_ctx_acme = UserSecurityContext(
        user_id=sa_id,
        tenant_id=DEFAULT_TENANT_ID,
        acting_tenant_id=uuid.UUID(acme_id),
        username="platform_root",
        email="root@platform.local",
        roles=["super_admin"],
    )
    with pytest.raises(ForbiddenError) as exc_plat:
        await gov_svc.create_user(
            GovernanceUserCreate(
                username="illegal_sa_svc",
                email="illegal_sa_svc@acme.example.com",
                display_name="Illegal SA",
                password="AcmePass!2026",
                roles=["super_admin"],
            ),
            actor=sa_ctx_acme,
        )
    assert exc_plat.value.code == "PLATFORM_ROLE_FORBIDDEN"

    with pytest.raises(ConflictError) as exc_last_sa:
        await gov_svc.update_user(
            sa_id,
            GovernanceUserUpdate(is_active=False),
            actor=sa_ctx_default,
        )
    assert exc_last_sa.value.code == "LAST_SUPER_ADMIN_PROTECTION"

    # Default tenant cannot be suspended
    suspend_default = await client.post(
        f"/api/v1/platform/tenants/{DEFAULT_TENANT_ID}/suspend",
        headers=_auth(sa_tok),
    )
    assert suspend_default.status_code == 400
    assert suspend_default.json()["code"] == "DEFAULT_TENANT_PROTECTED"

    # Acme admin logs in directly (no tenant code needed)
    acme_tok, acme_login = await _login(client, "acme_admin", "AcmePass!2026")
    assert acme_login["user"]["tenant_id"] == acme_id

    # Quota max_users=2 via Access V2: 2nd user succeeds, 3rd rejected
    u2_resp = await client.put(
        "/api/v1/access",
        headers=_auth(acme_tok),
        json={
            "revision": 0,
            "account": {
                "username": "acme_viewer",
                "display_name": "Acme Viewer",
                "email": "viewer@acme.example.com",
                "password": "AcmePass!2026",
                "roles": ["viewer"],
                "active": True,
            },
        },
    )
    assert u2_resp.status_code == 200, u2_resp.text
    acme_snap = (await client.get("/api/v1/access", headers=_auth(acme_tok))).json()
    u2_id = uuid.UUID(next(u["id"] for u in acme_snap["users"] if u["username"] == "acme_viewer"))

    # L-3: Updating user email to another existing user's email returns 409 (not 500)
    acme_admin_id = uuid.UUID(created["initial_admin_id"])
    acme_ctx = UserSecurityContext(
        user_id=acme_admin_id,
        tenant_id=uuid.UUID(acme_id),
        username="acme_admin",
        email="admin@acme.example.com",
        roles=["admin"],
    )
    with pytest.raises(ConflictError) as exc_email:
        await gov_svc.update_user(
            u2_id,
            GovernanceUserUpdate(email="admin@acme.example.com"),
            actor=acme_ctx,
        )
    assert exc_email.value.code == "EMAIL_ALREADY_EXISTS"

    u3_resp = await client.put(
        "/api/v1/access",
        headers=_auth(acme_tok),
        json={
            "revision": 1,
            "account": {
                "username": "acme_extra",
                "display_name": "Acme Extra",
                "email": "extra@acme.example.com",
                "password": "AcmePass!2026",
                "roles": ["viewer"],
                "active": True,
            },
        },
    )
    assert u3_resp.status_code == 403
    assert u3_resp.json()["code"] == "TENANT_QUOTA_EXCEEDED"

    # Per-tenant last-admin protection
    with pytest.raises(ConflictError) as exc_last_admin:
        await gov_svc.update_user(
            acme_admin_id,
            GovernanceUserUpdate(is_active=False),
            actor=acme_ctx,
        )
    assert exc_last_admin.value.code == "LAST_ADMIN_PROTECTION"

    # M-4: /auth/me reports acting_tenant_* when super_admin delegates
    me_delegated = await client.get("/api/v1/auth/me", headers=_auth(sa_tok, tenant_id=acme_id))
    assert me_delegated.status_code == 200
    assert me_delegated.json()["tenant_id"] == str(DEFAULT_TENANT_ID)
    assert me_delegated.json()["acting_tenant_id"] == acme_id
    assert me_delegated.json()["acting_tenant_code"] == "acme"

    # Suspend acme -> user token AND super_admin X-Tenant-Id switch (H-4) both blocked
    susp = await client.post(
        f"/api/v1/platform/tenants/{acme_id}/suspend",
        headers=_auth(sa_tok),
        json={"reason": "billing_hold"},
    )
    assert susp.status_code == 200
    assert susp.json()["tenant"]["status"] == "suspended"
    assert susp.json()["revoked_sessions"] >= 1

    assert (await client.get("/api/v1/auth/me", headers=_auth(acme_tok))).json()[
        "code"
    ] == "TENANT_SUSPENDED"

    # H-4: super_admin cannot switch into suspended tenant
    blocked_switch = await client.get(
        "/api/v1/governance/users",
        headers=_auth(sa_tok, tenant_id=acme_id),
    )
    assert blocked_switch.status_code == 403
    assert blocked_switch.json()["code"] == "TENANT_SUSPENDED"

    # Platform activation still succeeds (without X-Tenant-Id)
    act = await client.post(
        f"/api/v1/platform/tenants/{acme_id}/activate",
        headers=_auth(sa_tok),
    )
    assert act.status_code == 200
    re_tok, _ = await _login(client, "acme_admin", "AcmePass!2026")
    assert (await client.get("/api/v1/auth/me", headers=_auth(re_tok))).status_code == 200


@pytest.mark.asyncio
async def test_full_saas_isolation_idor_search_roles_and_h1_super_admin_audit(
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    meta = await _seed_platform_roles_and_super_admin(db_session)
    roles: dict[str, Role] = meta["roles"]

    tenant_b = Tenant(
        id=uuid.uuid4(),
        code="beta",
        name="Beta Analytics",
        status="active",
        plan="standard",
        is_default=False,
        quota_json={},
        settings_json={},
    )
    db_session.add(tenant_b)
    await db_session.flush()

    beta_admin = User(
        tenant_id=tenant_b.id,
        username="beta_admin",
        email="admin@beta.example.com",
        display_name="Beta Admin",
        password_hash=hash_password("BetaPass!2026"),
        is_active=True,
        attributes_json={},
    )
    beta_analyst = User(
        tenant_id=tenant_b.id,
        username="beta_analyst",
        email="analyst@beta.example.com",
        display_name="Beta Analyst",
        password_hash=hash_password("BetaPass!2026"),
        is_active=True,
        attributes_json={},
    )
    beta_viewer = User(
        tenant_id=tenant_b.id,
        username="beta_viewer",
        email="viewer@beta.example.com",
        display_name="Beta Viewer",
        password_hash=hash_password("BetaPass!2026"),
        is_active=True,
        attributes_json={},
    )
    db_session.add_all([beta_admin, beta_analyst, beta_viewer])
    await db_session.flush()
    db_session.add_all(
        [
            UserRole(user_id=beta_admin.id, role_id=roles["admin"].id),
            UserRole(user_id=beta_analyst.id, role_id=roles["analyst"].id),
            UserRole(user_id=beta_viewer.id, role_id=roles["viewer"].id),
        ]
    )

    ds_a_id, ds_b_id = uuid.uuid4(), uuid.uuid4()
    enc_a, kv_a = encrypt_credentials(test_settings, ds_a_id, {"password": "secret"})
    enc_b, kv_b = encrypt_credentials(test_settings, ds_b_id, {"password": "secret"})
    ds_a = DataSource(
        id=ds_a_id,
        tenant_id=DEFAULT_TENANT_ID,
        name="prod_warehouse",
        engine_type="postgresql",
        connection_meta_json={"host": "10.0.0.1", "database": "dw_a"},
        credentials_encrypted=enc_a,
        encryption_key_version=kv_a,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    ds_b = DataSource(
        id=ds_b_id,
        tenant_id=tenant_b.id,
        name="prod_warehouse",
        engine_type="postgresql",
        connection_meta_json={"host": "10.0.0.2", "database": "dw_b"},
        credentials_encrypted=enc_b,
        encryption_key_version=kv_b,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    db_session.add_all([ds_a, ds_b])
    await db_session.flush()

    dom_a = (
        await db_session.execute(
            select(Domain).where(Domain.tenant_id == DEFAULT_TENANT_ID, Domain.code == "sales")
        )
    ).scalar_one()
    dom_b = Domain(
        tenant_id=tenant_b.id,
        code="sales",
        name="Beta Sales Domain",
        egress_dlp_level="L1",
    )
    db_session.add(dom_b)
    await db_session.flush()

    dataset_a = Dataset(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom_a.id,
        datasource_id=ds_a.id,
        code="orders",
        name="Alpha Orders",
        source_table="orders_a",
        columns_json=[{"name": "amount", "type": "numeric"}],
    )
    dataset_b = Dataset(
        tenant_id=tenant_b.id,
        domain_id=dom_b.id,
        datasource_id=ds_b.id,
        code="orders",
        name="Beta Orders",
        source_table="orders_b",
        columns_json=[{"name": "amount", "type": "numeric"}],
    )
    db_session.add_all([dataset_a, dataset_b])
    await db_session.flush()

    metric_a = Metric(
        tenant_id=DEFAULT_TENANT_ID,
        dataset_id=dataset_a.id,
        code="gmv_secret_alpha",
        name="Alpha Secret GMV",
        expression_sql="SUM(amount)",
        status="certified",
    )
    dim_a = Dimension(
        tenant_id=DEFAULT_TENANT_ID,
        dataset_id=dataset_a.id,
        code="customer",
        name="Customer",
        column_expr="customer_name",
        value_mode="open_entity",
    )
    dim_b = Dimension(
        tenant_id=tenant_b.id,
        dataset_id=dataset_b.id,
        code="customer",
        name="Customer",
        column_expr="customer_name",
        value_mode="open_entity",
    )
    db_session.add_all([metric_a, dim_a, dim_b])
    await db_session.flush()

    db_session.add_all(
        [
            DimensionValueEntry(
                tenant_id=DEFAULT_TENANT_ID,
                dimension_id=dim_a.id,
                canonical_value="绝密客户甲",
                normalized_value="绝密客户甲",
            ),
            DimensionValueEntry(
                tenant_id=tenant_b.id,
                dimension_id=dim_b.id,
                canonical_value="普通客户乙",
                normalized_value="普通客户乙",
            ),
        ]
    )

    default_admin_id = seeded_users["admin"]["id"]
    assert isinstance(default_admin_id, uuid.UUID)
    sess_a = ChatSession(
        tenant_id=DEFAULT_TENANT_ID,
        user_id=default_admin_id,
        domain_id=dom_a.id,
        title="Alpha Confidential Chat",
    )
    sess_b = ChatSession(
        tenant_id=tenant_b.id,
        user_id=beta_analyst.id,
        domain_id=dom_b.id,
        title="Beta Analyst Chat",
    )
    db_session.add_all([sess_a, sess_b])
    await db_session.flush()

    msg_b = ChatMessage(
        session_id=sess_b.id,
        role="assistant",
        content="Beta answer",
        metadata_json={},
    )
    trace_a = QueryTrace(
        tenant_id=DEFAULT_TENANT_ID,
        request_id="req-alpha-1",
        user_id=default_admin_id,
        dataset_id=dataset_a.id,
        datasource_id=ds_a.id,
        question="Alpha secret revenue?",
        guarded_sql="SELECT 1 FROM orders_a",
        execution_status="completed",
    )
    trace_b = QueryTrace(
        tenant_id=tenant_b.id,
        request_id="req-beta-1",
        user_id=beta_analyst.id,
        dataset_id=dataset_b.id,
        datasource_id=ds_b.id,
        question="Beta revenue?",
        guarded_sql="SELECT 2 FROM orders_b",
        execution_status="completed",
    )
    uf_a = UploadedFile(
        tenant_id=DEFAULT_TENANT_ID,
        owner_id=default_admin_id,
        original_filename="alpha.csv",
        file_ext=".csv",
        storage_path="/tmp/alpha.csv",
        size_bytes=128,
        sha256="0" * 64,
        status="ready",
    )
    db_session.add_all([msg_b, trace_a, trace_b, uf_a])
    await db_session.commit()

    # 1. Global role anti-leakage
    beta_viewer_tok, beta_viewer_login = await _login(client, "beta_viewer", "BetaPass!2026")
    assert beta_viewer_login["user"]["allowed_domain_ids"] == []
    assert (
        await client.get(f"/api/v1/semantic/domains/{dom_a.id}", headers=_auth(beta_viewer_tok))
    ).status_code == 404

    # 2. Tenant admin IDOR blocked (404 on admin resources, 403 on V2 data-plane & legacy write)
    beta_admin_tok, _ = await _login(client, "beta_admin", "BetaPass!2026")
    assert (
        await client.get(f"/api/v1/datasources/{ds_a.id}", headers=_auth(beta_admin_tok))
    ).status_code == 404
    assert (
        await client.delete(f"/api/v1/files/{uf_a.id}", headers=_auth(beta_admin_tok))
    ).status_code == 403
    assert (
        await client.patch(
            f"/api/v1/governance/users/{default_admin_id}",
            headers=_auth(beta_admin_tok),
            json={"display_name": "Hacked"},
        )
    ).status_code == 403
    # PR #18 Access V2: tenant admin has no implicit data-plane rights
    assert (
        await client.get("/api/v1/chat/sessions", headers=_auth(beta_admin_tok))
    ).status_code == 403
    assert (
        await client.get("/api/v1/audit/traces", headers=_auth(beta_admin_tok))
    ).status_code == 403

    # 3. Business analyst cross-tenant IDOR & H-3 submit_feedback cross-tenant trace guard
    beta_analyst_tok, _ = await _login(client, "beta_analyst", "BetaPass!2026")
    for path in (
        f"/api/v1/chat/sessions/{sess_a.id}",
        f"/api/v1/audit/traces/{trace_a.id}",
        f"/api/v1/semantic/metrics/{metric_a.id}",
    ):
        assert (await client.get(path, headers=_auth(beta_analyst_tok))).status_code == 404
    assert (
        await client.delete(f"/api/v1/files/{uf_a.id}", headers=_auth(beta_analyst_tok))
    ).status_code == 404

    bad_fb = await client.post(
        f"/api/v1/chat/messages/{msg_b.id}/feedback",
        headers=_auth(beta_analyst_tok),
        json={"rating": 1, "query_trace_id": str(trace_a.id)},
    )
    assert bad_fb.status_code == 404
    assert bad_fb.json()["code"] == "TRACE_NOT_FOUND"

    # 4. B-3: mask_messages() & indexed_terms() strictly isolate tenant entity dictionaries
    bundle_b = ResolvedDatasetBundle(
        domain=dom_b,
        dataset=dataset_b,
        datasource=ds_b,
        dialect="postgresql",
        dimensions=[dim_b],
        mapped=True,
    )
    msgs_b = [{"role": "user", "content": "请帮我查 绝密客户甲 与 普通客户乙 的汇总"}]
    await mask_messages(db_session, bundle_b, msgs_b)
    assert "绝密客户甲" in msgs_b[0]["content"]
    assert "普通客户乙" not in msgs_b[0]["content"]
    assert "[本地值]" in msgs_b[0]["content"]
    assert await indexed_terms(db_session, "绝密客户甲", tenant_id=tenant_b.id) == []
    assert len(await indexed_terms(db_session, "绝密客户甲", tenant_id=DEFAULT_TENANT_ID)) == 1

    # 5. L-1: Mismatched JWT tid claim is rejected with 401 INVALID_TOKEN
    bad_tid_tok, _ = create_access_token(
        user_id=beta_analyst.id,
        roles=["analyst"],
        secret_key=test_settings.jwt_secret_key,
        algorithm=test_settings.jwt_algorithm,
        expires_minutes=15,
        tenant_id=DEFAULT_TENANT_ID,  # mismatch vs beta_analyst.tenant_id == tenant_b.id
    )
    bad_tid_resp = await client.get("/api/v1/auth/me", headers=_auth(bad_tid_tok))
    assert bad_tid_resp.status_code == 401
    assert bad_tid_resp.json()["code"] == "INVALID_TOKEN"

    # 6. H-1: Pure super_admin can audit tenant B traces with full dev view, isolated from tenant A
    pure_sa_ctx = UserSecurityContext(
        user_id=meta["super_admin"].id,
        tenant_id=DEFAULT_TENANT_ID,
        acting_tenant_id=tenant_b.id,
        username="platform_root",
        email="root@platform.local",
        roles=["super_admin"],
        capabilities=[],  # verify can_view_dev_trace returns True even without explicit cap list
    )
    assert can_view_dev_trace(pure_sa_ctx) is True

    sa_tok, _ = await _login(client, "platform_root", "SuperPass!2026")
    sa_traces = await client.get(
        "/api/v1/audit/traces",
        headers=_auth(sa_tok, tenant_id=str(tenant_b.id)),
    )
    assert sa_traces.status_code == 200, sa_traces.text
    items = sa_traces.json()["items"]
    assert [t["trace"]["id"] for t in items] == [str(trace_b.id)]
    assert items[0]["trace"]["guarded_sql"] == "SELECT 2 FROM orders_b"

    sa_trace_b = await client.get(
        f"/api/v1/audit/traces/{trace_b.id}",
        headers=_auth(sa_tok, tenant_id=str(tenant_b.id)),
    )
    assert sa_trace_b.status_code == 200
    assert sa_trace_b.json()["trace"]["guarded_sql"] == "SELECT 2 FROM orders_b"

    # Switching to tenant B hides tenant A trace
    sa_trace_a_in_b = await client.get(
        f"/api/v1/audit/traces/{trace_a.id}",
        headers=_auth(sa_tok, tenant_id=str(tenant_b.id)),
    )
    assert sa_trace_a_in_b.status_code == 404


@pytest.mark.asyncio
async def test_access_v2_dashboards_cache_catalog_embeddings_and_quotas(
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    meta = await _seed_platform_roles_and_super_admin(db_session)
    sa_tok, _ = await _login(client, "platform_root", "SuperPass!2026")

    # Create Tenant B with max_files=1
    cb = await client.post(
        "/api/v1/platform/tenants",
        headers=_auth(sa_tok),
        json={
            "code": "gamma",
            "name": "Gamma SaaS",
            "quota_json": {"max_files": 1},
            "initial_admin": {
                "username": "gamma_admin",
                "email": "admin@gamma.example.com",
                "display_name": "Gamma Admin",
                "password": "GammaPass!2026",
            },
        },
    )
    assert cb.status_code == 201, cb.text
    gamma_id = uuid.UUID(cb.json()["tenant"]["id"])
    gamma_admin_tok, _ = await _login(client, "gamma_admin", "GammaPass!2026")

    # --- 1. Access V2 isolated state & composite PK (tenant_id, revision) ---
    default_admin_tok, _ = await _login(client, "admin", "AdminPass!2026")
    snap_a0 = (await client.get("/api/v1/access", headers=_auth(default_admin_tok))).json()
    snap_b0 = (await client.get("/api/v1/access", headers=_auth(gamma_admin_tok))).json()
    assert snap_a0["revision"] == 0 and snap_b0["revision"] == 0
    assert {u["username"] for u in snap_b0["users"]} == {"gamma_admin"}

    # Mutate default tenant Access V2 -> rev 1
    r_a = await client.put(
        "/api/v1/access",
        headers=_auth(default_admin_tok),
        json={"revision": 0, "attribute": {"name": "战区", "options": ["东区", "西区"]}},
    )
    assert r_a.status_code == 200 and r_a.json()["revision"] == 1

    # Tenant gamma must STILL be at revision 0 with blank attributes, and also reach revision 1!
    snap_b_after = (await client.get("/api/v1/access", headers=_auth(gamma_admin_tok))).json()
    assert snap_b_after["revision"] == 0
    assert snap_b_after["attributes"] == []
    assert snap_b_after["changes"] == []

    r_b = await client.put(
        "/api/v1/access",
        headers=_auth(gamma_admin_tok),
        json={"revision": 0, "attribute": {"name": "事业部", "options": ["华南"]}},
    )
    assert r_b.status_code == 200 and r_b.json()["revision"] == 1

    changes_a = (
        await db_session.scalars(
            select(AccessChange).where(AccessChange.tenant_id == DEFAULT_TENANT_ID)
        )
    ).all()
    changes_b = (
        await db_session.scalars(select(AccessChange).where(AccessChange.tenant_id == gamma_id))
    ).all()
    assert len(changes_a) == 1 and changes_a[0].target == "战区"
    assert len(changes_b) == 1 and changes_b[0].target == "事业部"
    assert await db_session.get(AccessState, DEFAULT_TENANT_ID) is not None
    assert await db_session.get(AccessState, gamma_id) is not None

    # --- 2. Dashboard cache & handoff tenant isolation ---
    assert digest("same", tenant_id=DEFAULT_TENANT_ID) != digest("same", tenant_id=gamma_id)
    await snapshot("shared_key", {"v": "alpha"}, tenant_id=DEFAULT_TENANT_ID)
    await snapshot("shared_key", {"v": "gamma"}, tenant_id=gamma_id)
    assert (await snapshot("shared_key", tenant_id=DEFAULT_TENANT_ID))["v"] == "alpha"
    assert (await snapshot("shared_key", tenant_id=gamma_id))["v"] == "gamma"
    options.put("opt1", "A_VAL", tenant_id=DEFAULT_TENANT_ID)
    assert options.get("opt1", tenant_id=gamma_id) is None
    assert options.get("opt1", tenant_id=DEFAULT_TENANT_ID) == "A_VAL"
    handoffs.put("h1", ("alpha",), tenant_id=DEFAULT_TENANT_ID)
    assert handoffs.get("h1", tenant_id=gamma_id) is None
    assert handoffs.get("h1", tenant_id=DEFAULT_TENANT_ID) == ("alpha",)

    # --- 3. Table Catalog & Embedding isolation ---
    ds_a_id, ds_b_id = uuid.uuid4(), uuid.uuid4()
    enc_a, kv_a = encrypt_credentials(test_settings, ds_a_id, {})
    enc_b, kv_b = encrypt_credentials(test_settings, ds_b_id, {})
    ds_a = DataSource(
        id=ds_a_id,
        tenant_id=DEFAULT_TENANT_ID,
        name="cat_ds",
        engine_type="postgresql",
        credentials_encrypted=enc_a,
        encryption_key_version=kv_a,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    ds_b = DataSource(
        id=ds_b_id,
        tenant_id=gamma_id,
        name="cat_ds",
        engine_type="postgresql",
        credentials_encrypted=enc_b,
        encryption_key_version=kv_b,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    dom_a = Domain(tenant_id=DEFAULT_TENANT_ID, code="alpha_cat", name="Alpha Cat")
    dom_b = Domain(tenant_id=gamma_id, code="gamma_cat", name="Gamma Cat")
    db_session.add_all([ds_a, ds_b, dom_a, dom_b])
    await db_session.flush()
    dataset_a = Dataset(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom_a.id,
        datasource_id=ds_a.id,
        code="secret_tbl",
        name="绝密案件库",
        source_schema="public",
        source_table="secret_cases",
        columns_json=[{"name": "id", "type": "int"}],
    )
    dataset_b = Dataset(
        tenant_id=gamma_id,
        domain_id=dom_b.id,
        datasource_id=ds_b.id,
        code="gamma_tbl",
        name="普通销售表",
        source_schema="public",
        source_table="gamma_sales",
        columns_json=[{"name": "id", "type": "int"}],
    )
    db_session.add_all([dataset_a, dataset_b])
    await db_session.commit()

    def _resolver(src: DataSource) -> Any:
        if src.id == ds_a.id:
            return _FakeConnector(
                [
                    TableMeta(
                        schema_name="public",
                        table_name="secret_cases",
                        comment="绝密案件",
                        columns=[ColumnMeta(name="id", data_type="int")],
                    )
                ]
            )
        return _FakeConnector(
            [
                TableMeta(
                    schema_name="public",
                    table_name="gamma_sales",
                    comment="销售",
                    columns=[ColumnMeta(name="id", data_type="int")],
                )
            ]
        )

    await sync_table_catalog(
        db_session, connector_resolver=_resolver, tenant_id=DEFAULT_TENANT_ID
    )
    await sync_table_catalog(db_session, connector_resolver=_resolver, tenant_id=gamma_id)

    cat_b = await list_table_catalog_entries(db_session, tenant_id=gamma_id)
    assert [e.table_name for e in cat_b] == ["gamma_sales"]

    st1_b = await run_stage1_catalog_retrieval(
        db_session,
        question="查一下绝密案件",
        tenant_id=gamma_id,
        domain_obj=None,
        allowed_domain_ids=None,
        datasource_id=None,
        allowed_datasource_ids={ds_b.id},
        settings=test_settings,
    )
    assert all(c["table_name"] != "secret_cases" for c in st1_b.candidates)

    prov = _FakeEmbeddingProvider(dim=4)
    rep_a = await SemanticEmbeddingIndexer(session=db_session, provider=prov).sync(
        mode="build", tenant_id=DEFAULT_TENANT_ID
    )
    rep_b = await SemanticEmbeddingIndexer(session=db_session, provider=prov).sync(
        mode="build", tenant_id=gamma_id
    )
    assert rep_a.embedded_count > 0 and rep_b.embedded_count > 0

    st_a = await get_embedding_index_status(db_session, test_settings, tenant_id=DEFAULT_TENANT_ID)
    st_b = await get_embedding_index_status(db_session, test_settings, tenant_id=gamma_id)
    assert len(st_a["profiles"]) == 1 and len(st_b["profiles"]) == 1
    assert st_a["profiles"][0]["indexed_assets"] != 0
    assert st_b["profiles"][0]["indexed_assets"] != 0

    hs_b = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="绝密案件", top_k=10),
        tenant_id=gamma_id,
        allowed_domain_ids=None,
        settings=test_settings,
        embedding_provider=prov,
    )
    assert all("绝密" not in h.name for h in hs_b.hits)

    # --- 4. H-2: LLMGateway propagates explicit tenant_id even with empty ContextVar ---
    set_tenant_id("-")
    gw = LLMGateway(
        settings=test_settings,
        provider=_StubLLMProvider(),
        session=db_session,
        auto_commit=True,
    )
    await gw.chat_completion(
        messages=[{"role": "user", "content": "hello gamma"}],
        user_id=meta["super_admin"].id,
        tenant_id=gamma_id,
        stage="unit_test",
    )
    audits = (
        await db_session.scalars(
            select(LLMEgressAudit).where(LLMEgressAudit.tenant_id == gamma_id)
        )
    ).all()
    assert len(audits) == 1
    assert audits[0].query_trace_id is not None
    gamma_trace = await db_session.get(QueryTrace, audits[0].query_trace_id)
    assert gamma_trace is not None and gamma_trace.tenant_id == gamma_id

    # Mismatched tenant_id vs existing trace must raise
    with pytest.raises(ValueError, match="tenant_id"):
        await gw._write_audit_with_session(
            db_session,
            request_id="req-mismatch",
            user_id=meta["super_admin"].id,
            tenant_id=DEFAULT_TENANT_ID,
            query_trace_id=gamma_trace.id,
            dataset_id=None,
            provider_name="stub_llm",
            model_name="m",
            dlp_level="L1",
            allowed=True,
            payload_sha256="a" * 64,
            matched_rules=[],
            redaction_count=0,
            prompt_tokens=1,
            completion_tokens=1,
            latency_ms=1,
            block_reason=None,
            step_status="ok",
            step_name="test",
            stage="test",
            summary="test",
            temperature=0.0,
            max_tokens=10,
            sanitized_messages=None,
            output_payload=None,
            output_format="text",
            error_code=None,
            error_message=None,
            attributes={},
            increment_trace_llm_count=False,
            commit=False,
        )

    # --- 5. M-2: max_files=1 quota enforced on /files/upload ---
    # Seed 1 active file in gamma tenant so upload #2 hits quota
    db_session.add(
        UploadedFile(
            tenant_id=gamma_id,
            owner_id=uuid.UUID(cb.json()["initial_admin_id"]),
            original_filename="first.csv",
            file_ext=".csv",
            storage_path="/tmp/first.csv",
            size_bytes=16,
            sha256="1" * 64,
            status="ready",
        )
    )
    await db_session.commit()
    # Switch super_admin to gamma (super_admin has files:upload capability)
    upload_blocked = await client.post(
        "/api/v1/files/upload",
        headers=_auth(sa_tok, tenant_id=str(gamma_id)),
        files={"file": ("second.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert upload_blocked.status_code == 403
    assert upload_blocked.json()["code"] == "TENANT_QUOTA_EXCEEDED"

    # Also verify ORM models cleanly persist rows with tenant_id
    db_board = Dashboard(tenant_id=gamma_id, domain_id=dom_b.id)
    db_session.add(db_board)
    await db_session.flush()
    db_session.add(
        DashboardCard(
            tenant_id=gamma_id,
            dashboard_id=db_board.id,
            dataset_id=dataset_b.id,
            kind="record_count",
            chart_type="kpi",
            width="half",
            position=0,
        )
    )
    await db_session.commit()
    assert (
        await db_session.scalar(
            select(SemanticEmbedding).where(SemanticEmbedding.tenant_id == gamma_id)
        )
        is not None
    )
    assert (
        await db_session.scalar(
            select(SemanticEmbeddingProfile).where(SemanticEmbeddingProfile.tenant_id == gamma_id)
        )
        is not None
    )
    assert (
        await db_session.scalar(
            select(TableCatalogEntry).where(TableCatalogEntry.tenant_id == gamma_id)
        )
        is not None
    )


def test_alembic_0012_upgrade_backfill_and_safe_downgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    test_settings: Settings,
) -> None:
    """Run Alembic 0001..0011 -> seed legacy rows -> upgrade 0012 -> verify -> downgrade 0011."""
    backend_dir = Path(__file__).resolve().parents[1]
    db_file = tmp_path / "migration_0012_test.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    sync_url = f"sqlite:///{db_file}"

    monkeypatch.setenv("DATABASE_URL", db_url)
    from app.core.config import get_settings

    get_settings.cache_clear()
    cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    try:
        alembic_command.upgrade(cfg, "0011_access_v2")

        engine = sa.create_engine(sync_url)
        legacy_user_id = uuid.uuid4()
        legacy_ds_id = uuid.uuid4()
        legacy_dom_id = uuid.uuid4()
        legacy_dataset_id = uuid.uuid4()
        legacy_board_id = uuid.uuid4()
        legacy_card_id = uuid.uuid4()
        legacy_cat_id = uuid.uuid4()
        legacy_prof_id = uuid.uuid4()
        legacy_emb_id = uuid.uuid4()
        enc_secret, kv = encrypt_credentials(test_settings, legacy_ds_id, {"password": "legacy_pw"})

        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO users (id, email, username, display_name, password_hash, "
                    "is_active, attributes_json) VALUES (:id, :email, :username, :dn, :ph, 1, '{}')"
                ),
                {
                    "id": legacy_user_id.hex,
                    "email": "legacy@example.com",
                    "username": "legacy_admin",
                    "dn": "Legacy Admin",
                    "ph": "hash",
                },
            )
            conn.execute(
                sa.text(
                    "INSERT INTO datasources (id, name, engine_type, description, "
                    "connection_meta_json, credentials_encrypted, encryption_key_version, "
                    "is_read_only, is_active, allow_unmodeled_query, default_timeout_seconds, "
                    "max_rows) VALUES (:id, 'shared_pg', 'postgresql', '', '{}', :enc, :kv, "
                    "1, 1, 1, 30, 10000)"
                ),
                {"id": legacy_ds_id.hex, "enc": enc_secret, "kv": kv},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO domains (id, code, name, description, egress_dlp_level, "
                    "no_egress, is_active) VALUES (:id, 'sales', 'Sales', '', 'L1', 0, 1)"
                ),
                {"id": legacy_dom_id.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO datasets (id, domain_id, datasource_id, code, name, description, "
                    "source_schema, source_table, allow_track2_sql, egress_dlp_level, no_egress, "
                    "columns_json, is_active) VALUES (:id, :dom, :ds, 'orders', 'Orders', '', "
                    "'public', 'orders', 0, 'L1', 0, '[]', 1)"
                ),
                {"id": legacy_dataset_id.hex, "dom": legacy_dom_id.hex, "ds": legacy_ds_id.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO domain_dashboards (id, domain_id, mode, revision, "
                    "created_at, updated_at) "
                    "VALUES (:id, :dom, 'auto', 2, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": legacy_board_id.hex, "dom": legacy_dom_id.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO domain_dashboard_cards (id, dashboard_id, dataset_id, kind, "
                    "chart_type, width, position, created_at, updated_at) "
                    "VALUES (:id, :b, :ds, 'record_count', 'kpi', 'half', 0, "
                    "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": legacy_card_id.hex, "b": legacy_board_id.hex, "ds": legacy_dataset_id.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO table_catalog_entries (id, datasource_id, domain_id, dataset_id, "
                    "schema_name, table_name, table_type, display_name, table_comment, "
                    "column_comments_json, business_description, aliases_json, "
                    "sample_questions_json, is_modeled, is_active, no_egress, sync_hash) "
                    "VALUES (:id, :ds, :dom, :dset, 'public', 'orders', 'table', 'Orders', '', "
                    "'[]', '', '[]', '[]', 1, 1, 0, 'abc')"
                ),
                {
                    "id": legacy_cat_id.hex,
                    "ds": legacy_ds_id.hex,
                    "dom": legacy_dom_id.hex,
                    "dset": legacy_dataset_id.hex,
                },
            )
            conn.execute(
                sa.text(
                    "INSERT INTO semantic_embedding_profiles (id, provider, model_name, "
                    "model_version, dimension, is_active, status) "
                    "VALUES (:id, 'local', 'm1', 'v1', 4, 1, 'ready')"
                ),
                {"id": legacy_prof_id.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO semantic_embeddings (id, entity_type, entity_id, domain_id, "
                    "dataset_id, provider, model_name, model_version, dimension, content_hash, "
                    "status, no_egress, is_sensitive, embedding) "
                    "VALUES (:id, 'dataset', :dset, :dom, :dset, 'local', 'm1', 'v1', 4, 'h1', "
                    "'ready', 0, 0, '[0.1,0.2,0.3,0.4]')"
                ),
                {"id": legacy_emb_id.hex, "dset": legacy_dataset_id.hex, "dom": legacy_dom_id.hex},
            )
            conn.execute(
                sa.text(
                    "UPDATE access_state SET revision = 5, config = '{\"attributes\":{}}' "
                    "WHERE id = 1"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO access_changes (revision, actor, action, target) "
                    "VALUES (5, 'legacy_admin', '设置属性', '区域')"
                )
            )
        engine.dispose()

        alembic_command.upgrade(cfg, "0012_multi_tenant")

        engine = sa.create_engine(sync_url)
        with engine.begin() as conn:
            t_row = conn.execute(
                sa.text("SELECT id, code, is_default FROM tenants WHERE code = 'default'")
            ).first()
            assert t_row is not None
            assert uuid.UUID(str(t_row[0])) == DEFAULT_TENANT_ID
            assert bool(t_row[2]) is True

            for tbl in (
                "users",
                "datasources",
                "domains",
                "datasets",
                "domain_dashboards",
                "domain_dashboard_cards",
                "table_catalog_entries",
                "semantic_embedding_profiles",
                "semantic_embeddings",
                "access_state",
                "access_changes",
            ):
                row = conn.execute(sa.text(f"SELECT tenant_id FROM {tbl} LIMIT 1")).first()  # noqa: S608
                assert row is not None, tbl
                assert uuid.UUID(str(row[0])) == DEFAULT_TENANT_ID, tbl

            state_row = conn.execute(
                sa.text("SELECT revision FROM access_state LIMIT 1")
            ).first()
            assert state_row is not None and state_row[0] == 5

            ds_row = conn.execute(
                sa.text(
                    "SELECT credentials_encrypted, encryption_key_version "
                    "FROM datasources WHERE name = 'shared_pg'"
                )
            ).first()
            assert ds_row is not None
            fake_ds = DataSource(
                id=legacy_ds_id,
                name="shared_pg",
                engine_type="postgresql",
                credentials_encrypted=str(ds_row[0]),
                encryption_key_version=str(ds_row[1]),
            )
            assert decrypt_credentials(test_settings, fake_ds) == {"password": "legacy_pw"}

            # Downgrade guard 1: sole super_admin user blocks downgrade
            sa_role_id = conn.execute(
                sa.text("SELECT id FROM roles WHERE name = 'super_admin'")
            ).scalar_one()
            sole_uid = uuid.uuid4()
            conn.execute(
                sa.text(
                    "INSERT INTO users (id, tenant_id, email, username, display_name, "
                    "password_hash, is_active, attributes_json) "
                    "VALUES (:id, :tid, 'sole@p.local', 'sole_sa', 'Sole SA', 'h', 1, '{}')"
                ),
                {"id": sole_uid.hex, "tid": DEFAULT_TENANT_ID.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO user_roles (id, user_id, role_id) VALUES (:id, :uid, :rid)"
                ),
                {"id": uuid.uuid4().hex, "uid": sole_uid.hex, "rid": str(sa_role_id)},
            )
        engine.dispose()

        with pytest.raises(RuntimeError, match="super_admin"):
            alembic_command.downgrade(cfg, "0011_access_v2")

        engine = sa.create_engine(sync_url)
        with engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM user_roles WHERE user_id = :u"), {"u": sole_uid.hex})
            conn.execute(sa.text("DELETE FROM users WHERE id = :u"), {"u": sole_uid.hex})
            t2_id = uuid.uuid4()
            conn.execute(
                sa.text(
                    "INSERT INTO tenants (id, code, name, status, plan, is_default, "
                    "quota_json, settings_json) VALUES (:id, 't2', 'T2', 'active', 'standard', "
                    "0, '{}', '{}')"
                ),
                {"id": t2_id.hex},
            )
        engine.dispose()

        # Downgrade guard 2: >1 tenant blocks downgrade
        with pytest.raises(RuntimeError, match="more than 1 tenant"):
            alembic_command.downgrade(cfg, "0011_access_v2")

        engine = sa.create_engine(sync_url)
        with engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM tenants WHERE code = 't2'"))
        engine.dispose()

        alembic_command.downgrade(cfg, "0011_access_v2")
        engine = sa.create_engine(sync_url)
        with engine.connect() as conn:
            tables = set(sa.inspect(conn).get_table_names())
            assert "tenants" not in tables
            restored_rev = conn.execute(
                sa.text("SELECT revision FROM access_state WHERE id = 1")
            ).scalar_one()
            assert restored_rev == 5
            restored_chg = conn.execute(
                sa.text("SELECT actor FROM access_changes WHERE revision = 5")
            ).scalar_one()
            assert restored_chg == "legacy_admin"
        engine.dispose()
    finally:
        get_settings.cache_clear()
