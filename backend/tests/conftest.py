"""Shared pytest fixtures using in-memory async SQLite (no external PG/Redis needed)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from app.core.config import Settings, get_settings
from app.core.crypto import generate_master_key_b64
from app.core.security import hash_password
from app.db.models import (
    DEFAULT_TENANT_CODE,
    DEFAULT_TENANT_ID,
    DEFAULT_TENANT_NAME,
    Base,
    Domain,
    DomainPermission,
    Role,
    Tenant,
    User,
    UserRole,
)
from app.db.session import get_db_session
from app.main import create_app
from app.modules.auth.dependencies import require_roles
from app.modules.query_guard.contracts import UserSecurityContext
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool


@pytest.fixture()
def test_settings() -> Settings:
    return Settings(
        app_env="test",
        # Local intranet opt-ins must not alter the default-deny test environment.
        allow_private_datasource_hosts=False,
        database_url="sqlite+aiosqlite:///:memory:",
        jwt_secret_key="test-only-jwt-secret-key-with-sufficient-entropy-123456",
        credentials_master_key=generate_master_key_b64(),
        refresh_cookie_secure=False,
        refresh_cookie_samesite="lax",
        access_token_expire_minutes=15,
        refresh_token_expire_days=7,
    )


@pytest.fixture()
async def db_engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    async with factory() as seed_session:
        seed_session.add(
            Tenant(
                id=DEFAULT_TENANT_ID,
                code=DEFAULT_TENANT_CODE,
                name=DEFAULT_TENANT_NAME,
                status="active",
                plan="enterprise",
                is_default=True,
                quota_json={},
                settings_json={},
            )
        )
        await seed_session.commit()
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture()
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    factory = async_sessionmaker(
        bind=db_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    async with factory() as session:
        yield session


@pytest.fixture()
async def seeded_users(db_session: AsyncSession) -> dict[str, dict[str, object]]:
    admin_role = Role(name="admin", description="Administrator", is_system=True)
    analyst_role = Role(name="analyst", description="Data Analyst", is_system=True)
    viewer_role = Role(name="viewer", description="Business Viewer", is_system=True)
    db_session.add_all([admin_role, analyst_role, viewer_role])
    await db_session.flush()

    sales_domain = Domain(code="sales", name="Sales", egress_dlp_level="L1")
    db_session.add(sales_domain)
    await db_session.flush()

    admin_user = User(
        email="admin@example.com",
        username="admin",
        display_name="Admin User",
        password_hash=hash_password("AdminPass!2026"),
        is_active=True,
        attributes_json={"region": ["all"], "dept": "platform"},
    )
    viewer_user = User(
        email="viewer@example.com",
        username="viewer",
        display_name="Viewer User",
        password_hash=hash_password("ViewerPass!2026"),
        is_active=True,
        attributes_json={"region": ["east"], "dept": "sales"},
    )
    inactive_user = User(
        email="disabled@example.com",
        username="disabled",
        display_name="Disabled User",
        password_hash=hash_password("DisabledPass!2026"),
        is_active=False,
        attributes_json={},
    )
    db_session.add_all([admin_user, viewer_user, inactive_user])
    await db_session.flush()

    db_session.add_all(
        [
            UserRole(user_id=admin_user.id, role_id=admin_role.id),
            UserRole(user_id=viewer_user.id, role_id=viewer_role.id),
            DomainPermission(
                domain_id=sales_domain.id,
                subject_type="role",
                subject_id=viewer_role.id,
                permission="read",
            ),
        ]
    )
    await db_session.commit()

    return {
        "admin": {
            "id": admin_user.id,
            "username": "admin",
            "email": "admin@example.com",
            "password": "AdminPass!2026",
        },
        "viewer": {
            "id": viewer_user.id,
            "username": "viewer",
            "email": "viewer@example.com",
            "password": "ViewerPass!2026",
            "domain_id": sales_domain.id,
        },
        "disabled": {
            "id": inactive_user.id,
            "username": "disabled",
            "password": "DisabledPass!2026",
        },
    }


@pytest.fixture()
def test_app(db_engine: AsyncEngine, test_settings: Settings) -> FastAPI:
    app = create_app(test_settings)
    factory = async_sessionmaker(
        bind=db_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    def _override_settings() -> Settings:
        return test_settings

    app.dependency_overrides[get_db_session] = _override_session
    app.dependency_overrides[get_settings] = _override_settings

    @app.get("/api/v1/_test/admin-only")
    async def admin_only(
        ctx: UserSecurityContext = Depends(require_roles("admin")),
    ) -> dict[str, object]:
        return {"user_id": str(ctx.user_id), "roles": ctx.roles}

    @app.get("/api/v1/_test/analyst-or-admin")
    async def analyst_or_admin(
        ctx: UserSecurityContext = Depends(require_roles("admin", "analyst")),
    ) -> dict[str, object]:
        return {"allowed_domains": [str(d) for d in ctx.allowed_domain_ids]}

    @app.get("/api/v1/_test/explode")
    async def explode() -> None:
        raise RuntimeError(f"boom {uuid.uuid4().hex}")

    return app


@pytest.fixture()
async def client(test_app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


@pytest.fixture
async def sales_operator(db_session, seeded_users):
    """Explicit business + own dev-trace grant for suites exercising the sales dataset.

    Keep the ordinary seeded admin pure. No role grants all business domains.
    """
    operator = Role(name="developer", description="Test business operator")
    db_session.add(operator)
    await db_session.flush()
    db_session.add_all(
        [
            UserRole(user_id=seeded_users["admin"]["id"], role_id=operator.id),
            DomainPermission(
                domain_id=seeded_users["viewer"]["domain_id"],
                subject_type="role",
                subject_id=operator.id,
                permission="read",
            ),
        ]
    )
    await db_session.commit()
    return operator
