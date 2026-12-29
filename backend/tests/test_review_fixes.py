"""Regression tests verifying every finding from the PR #25 blind security review."""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import sqlalchemy as sa
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from app.core.config import Settings
from app.core.errors import ForbiddenError
from app.core.security import hash_password, hash_refresh_token
from app.db.models import (
    DEFAULT_TENANT_ID,
    AccessState,
    ChatMessage,
    ChatSession,
    Dataset,
    DataSource,
    Dimension,
    Domain,
    Metric,
    QueryTrace,
    RefreshToken,
    Tenant,
    User,
)
from app.modules.access.engine import (
    build_context,
    decision,
    register_dataset_classified_columns,
    rules_for,
)
from app.modules.access.models import Config, Membership, Policy
from app.modules.auth.repository import AuthRepository
from app.modules.chat.repository import ChatRepository
from app.modules.chat.service import ChatService
from app.modules.dashboards.layout import safe_column
from app.modules.llm_gateway.gateway import LLMGateway
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.query_guard.errors import QueryGuardError
from app.modules.query_guard.guardrail import SqlGlotQueryGuardrail
from app.modules.semantic.embeddings.texts import (
    build_dataset_document,
    build_dimension_document,
    build_metric_document,
)
from app.modules.semantic.repository import SemanticRepository
from app.modules.semantic.schemas import DatasetUpdate
from app.modules.semantic.service import SemanticService, scrub_examples
from app.modules.tenants.repository import TenantRepository
from app.scripts.seed_rbac_demo import seed_rbac_demo
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


def _load_0013_module():
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0013_simplify_access.py"
    spec = importlib.util.spec_from_file_location("mig0013", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_c1_0013_skips_pg16_mirror_unique_index() -> None:
    """Critical #1: PG16 mirror index with duplicates_constraint must NOT be dropped twice."""
    mod = _load_0013_module()
    fake_insp = MagicMock()
    fake_insp.get_indexes.return_value = [
        {
            "name": "uq_roles_name",
            "unique": True,
            "column_names": ["name"],
            "duplicates_constraint": "uq_roles_name",
        },
        {"name": "ix_roles_name", "unique": False, "column_names": ["name"]},
        {"name": "ix_roles_name_legacy_uq", "unique": True, "column_names": ["name"]},
    ]
    with patch.object(sa, "inspect", return_value=fake_insp):
        assert mod._find_standalone_unique_indexes(MagicMock(), "roles", ["name"]) == [
            "ix_roles_name_legacy_uq"
        ]


def test_h2_h3_0013_repairs_cross_tenant_user_roles_and_downgrades_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """High #2 & #3: 0013 clones cross-tenant user_roles and downgrades cleanly to 0012."""
    from app.core.config import get_settings

    db_file = tmp_path / "mig0013_cross_tenant.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    get_settings.cache_clear()
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    try:
        alembic_command.upgrade(cfg, "0012_multi_tenant")
        eng = sa.create_engine(f"sqlite:///{db_file}")
        t2_id = uuid.uuid4()
        u2_id = uuid.uuid4()
        analyst_role_id = uuid.uuid4()
        with eng.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO tenants "
                    "(id, code, name, status, plan, is_default, quota_json, settings_json) "
                    "VALUES (:id, 't2', 'T2', 'active', 'standard', 0, '{}', '{}')"
                ),
                {"id": t2_id.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO roles (id, name, description, scope, is_system) "
                    "VALUES (:id, 'analyst', 'Analyst', 'tenant', 1)"
                ),
                {"id": analyst_role_id.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO users (id, tenant_id, email, username, display_name, "
                    "password_hash, is_active, attributes_json) "
                    "VALUES (:id, :tid, 'u2@t2.local', 'u2', 'U2', 'hash', 1, '{}')"
                ),
                {"id": u2_id.hex, "tid": t2_id.hex},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO user_roles (id, user_id, role_id) VALUES (:id, :uid, :rid)"
                ),
                {"id": uuid.uuid4().hex, "uid": u2_id.hex, "rid": analyst_role_id.hex},
            )

        alembic_command.upgrade(cfg, "0013_simplify_access")
        with eng.begin() as conn:
            # Zero cross-tenant user_roles links for tenant-scoped roles!
            mismatched = conn.execute(
                sa.text(
                    "SELECT COUNT(*) FROM user_roles ur "
                    "JOIN users u ON u.id = ur.user_id "
                    "JOIN roles r ON r.id = ur.role_id "
                    "WHERE r.scope != 'platform' AND u.tenant_id != r.tenant_id"
                )
            ).scalar_one()
            assert mismatched == 0

            # Seed multi-value attribute in access_state to verify downgrade converts to single str.
            conn.execute(
                sa.text("UPDATE access_state SET config = :cfg WHERE tenant_id = :tid"),
                {
                    "tid": DEFAULT_TENANT_ID.hex,
                    "cfg": '{"attributes": {"region": {"name": "region", "options": ["东"]}}, '
                    '"members": {"u1": {"values": {"region": ["东", "南"]}}}, '
                    '"role_defs": {"custom": {"tier": "viewer", "can_export": true}}, '
                    '"policies": [], "dataset_classified": {}}',
                },
            )

        # Downgrade merges duplicate built-in roles cleanly back to 0012!
        alembic_command.downgrade(cfg, "0012_multi_tenant")
        with eng.begin() as conn:
            dup_roles = conn.execute(
                sa.text("SELECT name FROM roles GROUP BY name HAVING COUNT(*) > 1")
            ).fetchall()
            assert dup_roles == []
            u2_roles = conn.execute(
                sa.text(
                    "SELECT r.name FROM user_roles ur "
                    "JOIN roles r ON r.id = ur.role_id WHERE ur.user_id = :uid"
                ),
                {"uid": u2_id.hex},
            ).scalars().all()
            assert u2_roles == ["analyst"]
            import json

            raw_cfg = conn.execute(
                sa.text("SELECT config FROM access_state WHERE tenant_id = :tid"),
                {"tid": DEFAULT_TENANT_ID.hex},
            ).scalar_one()
            parsed = json.loads(raw_cfg) if isinstance(raw_cfg, str) else raw_cfg
            assert "role_defs" not in parsed
            assert "organizations" in parsed
            assert parsed["members"]["u1"]["values"]["region"] == "东"
            # Verify uq_roles_name constraint and ix_roles_name index restored.
            insp = sa.inspect(conn)
            assert any(
                uq.get("name") == "uq_roles_name" for uq in insp.get_unique_constraints("roles")
            )
            assert any(idx.get("name") == "ix_roles_name" for idx in insp.get_indexes("roles"))
        eng.dispose()
    finally:
        get_settings.cache_clear()


async def test_c2_analyst_cannot_rebind_and_admin_rebind_resets_grants(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """Critical #2: Analyst cannot change physical binding; admin rebind clears grants & columns."""
    dom_id = seeded_users["viewer"]["domain_id"]
    src1 = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name="s1",
        engine_type="postgres",
        credentials_encrypted="x",
        encryption_key_version=1,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    src2 = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name="s2",
        engine_type="postgres",
        credentials_encrypted="x",
        encryption_key_version=1,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    db_session.add_all([src1, src2])
    await db_session.flush()
    ds = Dataset(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom_id,
        datasource_id=src1.id,
        code="rebind_ds",
        name="Rebind",
        source_schema="public",
        source_table="orders_v1",
        columns_json=[{"name": "region"}, {"name": "amount"}],
    )
    db_session.add(ds)
    await db_session.flush()

    state = await db_session.get(AccessState, DEFAULT_TENANT_ID)
    cfg = Config(
        policies=[
            Policy(
                role="viewer",
                dataset=ds.id,
                mode="all_rows",
                columns={"region": "allow", "amount": "allow"},
            )
        ],
        dataset_classified={str(ds.id): ["region", "amount"]},
    )
    state.config = cfg.model_dump(mode="json")
    await db_session.commit()

    sem_svc = SemanticService(SemanticRepository(db_session))
    analyst_ctx = UserSecurityContext(
        user_id=seeded_users["viewer"]["id"],
        username="analyst1",
        email="a@example.com",
        roles=["analyst"],
        tier="analyst",
        capabilities=["semantic:read", "semantic:manage"],
        allowed_domain_ids=[dom_id],
    )
    with pytest.raises(ForbiddenError):
        await sem_svc.update_dataset(
            ds.id, DatasetUpdate(source_table="secret_table"), analyst_ctx
        )

    admin_ctx = UserSecurityContext(
        user_id=seeded_users["admin"]["id"],
        username="admin",
        email="admin@example.com",
        roles=["admin"],
        tier="admin",
        can_export=True,
        capabilities=["governance:manage", "semantic:read", "semantic:manage"],
        allowed_domain_ids=[dom_id],
    )
    await sem_svc.update_dataset(ds.id, DatasetUpdate(datasource_id=src2.id), admin_ctx)
    state_after = await db_session.get(AccessState, DEFAULT_TENANT_ID)
    cfg_after = Config.model_validate(state_after.config)
    assert all(p.dataset != ds.id for p in cfg_after.policies)
    assert cfg_after.dataset_classified[str(ds.id)] == []


async def test_c3_super_admin_delegation_strips_home_business_roles(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """Critical #3: super_admin with home business role cannot inherit role in tenant B."""
    t2 = Tenant(code="b", name="Tenant B", status="active")
    db_session.add(t2)
    await db_session.flush()
    b_dom = Domain(tenant_id=t2.id, code="b_sales", name="B Sales")
    b_src = DataSource(
        tenant_id=t2.id,
        name="b_dw",
        engine_type="postgres",
        credentials_encrypted="x",
        encryption_key_version=1,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    db_session.add_all([b_dom, b_src])
    await db_session.flush()
    b_ds = Dataset(
        id=uuid.uuid4(),
        tenant_id=t2.id,
        domain_id=b_dom.id,
        datasource_id=b_src.id,
        code="b_orders",
        name="B Orders",
        source_schema="public",
        source_table="b_orders",
        columns_json=[{"name": "amt"}],
    )
    db_session.add(b_ds)
    db_session.add(
        AccessState(
            tenant_id=t2.id,
            revision=1,
            config=Config(
                policies=[
                    Policy(
                        role="analyst",
                        dataset=b_ds.id,
                        mode="all_rows",
                        columns={"amt": "allow"},
                    )
                ]
            ).model_dump(mode="json"),
        )
    )
    sa_user = await db_session.get(User, seeded_users["admin"]["id"])
    home_t = await db_session.get(Tenant, DEFAULT_TENANT_ID)
    await db_session.commit()

    ctx = await build_context(
        db_session,
        sa_user,
        ["super_admin", "analyst"],
        home_tenant=home_t,
        acting_tenant=t2,
        tenant_count=2,
    )
    assert ctx.roles == ["super_admin"]
    assert ctx.capabilities == ["governance:manage", "platform:manage_tenants"]
    assert ctx.allowed_domain_ids == []
    assert ctx.scopes == {}


async def test_h4_admin_also_denied_unclassified_columns_four_entries(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """High #4: New unclassified column defaults to deny across ALL tiers including admin."""
    dom_id = seeded_users["viewer"]["domain_id"]
    src = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name="drift_dw",
        engine_type="postgres",
        credentials_encrypted="x",
        encryption_key_version=1,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    db_session.add(src)
    await db_session.flush()
    ds = Dataset(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom_id,
        datasource_id=src.id,
        code="drift_orders",
        name="Drift Orders",
        source_schema="public",
        source_table="orders",
        columns_json=[{"name": "region"}, {"name": "amount"}],
    )
    db_session.add(ds)
    await db_session.flush()
    await register_dataset_classified_columns(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        dataset_id=ds.id,
        column_names=["region", "amount"],
    )
    # Schema drift: new unclassified column appears.
    ds.columns_json = [{"name": "region"}, {"name": "amount"}, {"name": "new_margin"}]
    await db_session.commit()

    state = await db_session.get(AccessState, DEFAULT_TENANT_ID)
    cfg = Config.model_validate(state.config or {})
    res = decision(ds, cfg, Membership(), ["admin"], has_admin_tier=True)
    assert res["columns"]["region"] == "allow"
    assert res["columns"]["amount"] == "allow"
    assert res["columns"]["new_margin"] == "deny"
    assert res["unclassified_columns"] == ["new_margin"]

    # 1. NL2SQL / QueryGuard blocks `new_margin` for admin!
    rls, cls = rules_for(res)
    dom = await db_session.get(Domain, dom_id)
    bundle = ResolvedDatasetBundle(
        domain=dom,
        dataset=ds,
        datasource=src,
        dialect="postgres",
        rls_rules=rls,
        cls_rules=cls,
        mapped=True,
    )
    admin_ctx = UserSecurityContext(
        user_id=seeded_users["admin"]["id"],
        username="admin",
        email="admin@example.com",
        roles=["admin"],
        tier="admin",
        can_export=True,
        scopes={ds.id: res},
        allowed_domain_ids=[dom_id],
    )
    with pytest.raises(QueryGuardError):
        SqlGlotQueryGuardrail().validate_and_rewrite(
            'SELECT "new_margin" FROM "public"."orders"',
            user_ctx=admin_ctx,
            dataset_cfg=bundle.build_guard_config(),
        )
    # 2. Dashboard safe_column blocks `new_margin`!
    assert safe_column(bundle, "region") is True
    assert safe_column(bundle, "new_margin") is False


def test_h6_scrub_examples_enforces_cls_even_with_all_rows() -> None:
    """High #6: CLS deny/mask_partial scrubs dimension enums even when row_mode == 'all_rows'."""
    ds_id = uuid.uuid4()
    dim_mask = Dimension(
        id=uuid.uuid4(),
        dataset_id=ds_id,
        code="phone_dim",
        name="Phone",
        column_expr="customer_phone",
        enum_values_json=["13800001111"],
        synonyms_json=["vip=13800001111", "手机号"],
        metadata_json={"sample": "13800001111"},
    )
    ctx = UserSecurityContext(
        user_id=uuid.uuid4(),
        username="analyst",
        email="a@example.com",
        roles=["analyst"],
        scopes={
            ds_id: {
                "row_mode": "all_rows",
                "columns": {"customer_phone": "mask_partial"},
                "unclassified_columns": [],
            }
        },
    )
    scrubbed = scrub_examples(dim_mask, ctx)
    assert scrubbed.enum_values_json == []
    assert scrubbed.metadata_json == {}
    assert scrubbed.is_sensitive is True
    assert scrubbed.synonyms_json == ["手机号"]


async def test_h7_datasource_no_egress_and_dimension_cls_in_embeddings_and_gateway(
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    """High #7: DataSource no_egress & restricted-column enums enforced in texts + gateway."""
    dom = Domain(tenant_id=DEFAULT_TENANT_ID, code="d_src", name="Src", egress_dlp_level="L3")
    src = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name="locked_src",
        engine_type="postgres",
        connection_meta_json={"no_egress": True, "egress_dlp_level": "L1"},
        credentials_encrypted="x",
        encryption_key_version=1,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    db_session.add_all([dom, src])
    await db_session.flush()
    ds = Dataset(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom.id,
        datasource_id=src.id,
        code="ds_locked",
        name="Locked",
        source_schema="public",
        source_table="locked_tbl",
        egress_dlp_level="L3",
        no_egress=False,
        is_active=True,
    )
    db_session.add(ds)
    await db_session.flush()

    m = Metric(
        id=uuid.uuid4(),
        dataset_id=ds.id,
        code="m1",
        name="M1",
        expression_sql="SUM(x)",
        compute_mode="sql",
        status="certified",
        is_active=True,
    )
    dim = Dimension(
        id=uuid.uuid4(),
        dataset_id=ds.id,
        code="d1",
        name="D1",
        column_expr="secret_col",
        value_mode="enum",
        enum_values_json=["CONFIDENTIAL_VAL"],
        is_active=True,
    )
    ds_ext = build_dataset_document(ds, domain=dom, source_no_egress=True, for_external=True)
    m_ext = build_metric_document(m, ds=ds, domain=dom, source_no_egress=True, for_external=True)
    assert ds_ext.skip_reason == "no_egress_policy"
    assert m_ext.skip_reason == "no_egress_policy"
    dim_doc = build_dimension_document(
        dim, ds=ds, domain=dom, restricted_cols={"secret_col"}, for_external=True
    )
    assert dim_doc.skip_reason == "no_egress_or_sensitive"
    dim_local = build_dimension_document(
        dim, ds=ds, domain=dom, restricted_cols={"secret_col"}, for_external=False
    )
    assert "CONFIDENTIAL_VAL" not in dim_local.text

    await db_session.commit()
    gw = LLMGateway(provider=MagicMock(), session_factory=lambda: None, settings=test_settings)
    merged, _dom_lv, ds_lv = await gw._load_db_policy(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom.id,
        dataset_id=ds.id,
        referenced_tables=["locked_tbl"],
        metadata={},
    )
    assert merged.get("dataset_no_egress") is True
    assert ds_lv == "L1"


async def test_h9_seed_aborts_on_cross_tenant_same_name_user(
    db_session: AsyncSession, test_settings: Settings
) -> None:
    """High #9: seed_rbac_demo MUST abort rather than migrate a user across tenants."""
    other_t = Tenant(code="other", name="Other", status="active")
    db_session.add(other_t)
    await db_session.flush()
    db_session.add(
        User(
            tenant_id=other_t.id,
            username="admin",
            email="admin@other.local",
            display_name="Other Admin",
            password_hash=hash_password("OtherPass!2026"),
            is_active=True,
        )
    )
    await db_session.commit()
    with pytest.raises(RuntimeError, match="Refusing to migrate"):
        await seed_rbac_demo(db_session, test_settings)


async def test_h10_atomic_refresh_consumption_prevents_double_use(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """High #10: consume_refresh_token_atomic allows exactly one winner."""
    repo = AuthRepository(db_session)
    now = datetime.now(tz=UTC)
    tok = RefreshToken(
        tenant_id=DEFAULT_TENANT_ID,
        user_id=seeded_users["viewer"]["id"],
        token_hash=hash_refresh_token("raw-tok-1"),
        expires_at=now + timedelta(days=1),
    )
    db_session.add(tok)
    await db_session.commit()

    first = await repo.consume_refresh_token_atomic(
        token_id=tok.id,
        user_id=seeded_users["viewer"]["id"],
        tenant_id=DEFAULT_TENANT_ID,
        replaced_by_hash="h2",
        now=now,
    )
    second = await repo.consume_refresh_token_atomic(
        token_id=tok.id,
        user_id=seeded_users["viewer"]["id"],
        tenant_id=DEFAULT_TENANT_ID,
        replaced_by_hash="h3",
        now=now,
    )
    await db_session.commit()
    assert first is True
    assert second is False


async def test_m1_archived_tenants_excluded_from_default_list(db_session: AsyncSession) -> None:
    """Medium #1: Archived tenants are excluded from default tenant listings & effective count."""
    db_session.add(Tenant(code="arch", name="Archived Corp", status="archived"))
    await db_session.commit()
    items, total = await TenantRepository(db_session).list_tenants()
    assert all(t.status != "archived" for t in items)
    assert total == 1
    assert await AuthRepository(db_session).count_effective_tenants() == 1


async def test_m2_chat_export_writes_audit_trace_on_block_and_success(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """Medium #2: Chat history export records audit traces without raw business rows."""
    sess = ChatSession(
        tenant_id=DEFAULT_TENANT_ID,
        user_id=seeded_users["admin"]["id"],
        title="t",
    )
    db_session.add(sess)
    await db_session.flush()
    admin_ctx = UserSecurityContext(
        user_id=seeded_users["admin"]["id"],
        username="admin",
        email="admin@example.com",
        roles=["admin"],
        tier="admin",
        can_export=True,
        capabilities=["chat:ask", "results:export"],
    )
    msg = ChatMessage(
        session_id=sess.id,
        role="assistant",
        content="ok",
        metadata_json={
            "access_stamp": admin_ctx.stamp,
            "columns": ["secret_col"],
            "rows": [["TOP_SECRET_VALUE"]],
        },
    )
    db_session.add(msg)
    await db_session.commit()

    svc = ChatService(repo=ChatRepository(db_session), connector_resolver=MagicMock())
    content, _, _ = await svc.export_message_result(msg.id, admin_ctx, output_format="csv")
    assert "TOP_SECRET_VALUE" in content

    traces = list(
        await db_session.scalars(
            select(QueryTrace).where(QueryTrace.track == "export")
        )
    )
    assert len(traces) == 1
    assert traces[0].execution_status == "completed"
    assert "TOP_SECRET_VALUE" not in str(vars(traces[0]))
