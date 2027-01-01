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
from app.modules.access.models import (
    ColumnRule,
    Config,
    DataGroup,
    DatasetOverride,
    MemberBinding,
    Membership,
)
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
                sa.text("INSERT INTO user_roles (id, user_id, role_id) VALUES (:id, :uid, :rid)"),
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
            u2_roles = (
                conn.execute(
                    sa.text(
                        "SELECT r.name FROM user_roles ur "
                        "JOIN roles r ON r.id = ur.role_id WHERE ur.user_id = :uid"
                    ),
                    {"uid": u2_id.hex},
                )
                .scalars()
                .all()
            )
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
        data_groups={
            "rebind_grp": DataGroup(
                id="rebind_grp",
                name="重绑测试组",
                extra_datasets=[ds.id],
                overrides={
                    str(ds.id): DatasetOverride(
                        row_mode="all_rows",
                        columns={"region": "allow", "amount": "allow"},
                    )
                },
            )
        },
        known_columns={str(ds.id): ["region", "amount"]},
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
        await sem_svc.update_dataset(ds.id, DatasetUpdate(source_table="secret_table"), analyst_ctx)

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
    assert ds.id not in cfg_after.data_groups["rebind_grp"].extra_datasets
    assert str(ds.id) not in cfg_after.data_groups["rebind_grp"].overrides
    assert cfg_after.known_columns[str(ds.id)] == []
    assert str(ds.id) in cfg_after.rebound_datasets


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
                data_groups={
                    "b_all": DataGroup(
                        id="b_all",
                        name="B 全量组",
                        extra_datasets=[b_ds.id],
                    )
                },
                members={str(seeded_users["admin"]["id"]): MemberBinding(groups=["b_all"])},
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
    """V3: Drift shows unreviewed_columns for admin; sensitive group rule blocks cols."""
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
    # Schema drift: new column appears; admin is NOT locked out and sees unreviewed_columns.
    ds.columns_json = [{"name": "region"}, {"name": "amount"}, {"name": "new_margin"}]
    await db_session.commit()

    state = await db_session.get(AccessState, DEFAULT_TENANT_ID)
    cfg = Config.model_validate(state.config or {})
    res_admin = decision(ds, cfg, Membership(), ["admin"], has_admin_tier=True)
    assert res_admin["columns"]["region"] == "allow"
    assert res_admin["columns"]["amount"] == "allow"
    assert res_admin["columns"]["new_margin"] == "allow"
    assert res_admin["unreviewed_columns"] == ["new_margin"]

    # A data group configured to deny `*margin` strictly blocks `new_margin` across Guardrail & BI!
    cfg.data_groups["strict_grp"] = DataGroup(
        id="strict_grp",
        name="严格脱敏组",
        extra_datasets=[ds.id],
        column_rule=ColumnRule(sensitive_action="deny", match_columns=["*margin"]),
    )
    res_grp = decision(
        ds,
        cfg,
        MemberBinding(groups=["strict_grp"]),
        ["viewer"],
        has_admin_tier=False,
    )
    assert res_grp["columns"]["new_margin"] == "deny"

    rls, cls = rules_for(res_grp)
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
    viewer_ctx = UserSecurityContext(
        user_id=seeded_users["viewer"]["id"],
        username="viewer",
        email="viewer@example.com",
        roles=["viewer"],
        tier="viewer",
        can_export=False,
        scopes={ds.id: res_grp},
        allowed_domain_ids=[dom_id],
    )
    with pytest.raises(QueryGuardError):
        SqlGlotQueryGuardrail().validate_and_rewrite(
            'SELECT "new_margin" FROM "public"."orders"',
            user_ctx=viewer_ctx,
            dataset_cfg=bundle.build_guard_config(),
        )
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

    traces = list(await db_session.scalars(select(QueryTrace).where(QueryTrace.track == "export")))
    assert len(traces) == 1
    assert traces[0].execution_status == "success"
    assert "TOP_SECRET_VALUE" not in str(vars(traces[0]))


async def test_r2_1_viewer_uuid_ask_resolves_registered_dataset(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """R2 Item 1: Opaque dataset UUID resolves to the registered dataset for authorized viewer."""
    from app.modules.nl2sql.policy_loader import resolve_dataset_bundle

    dom_id = seeded_users["viewer"]["domain_id"]
    src = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name="uuid_dw",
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
        code="uuid_sales",
        name="UUID Sales",
        source_schema="public",
        source_table="secret_phys_orders",
        columns_json=[{"name": "region"}],
        is_active=True,
    )
    db_session.add(ds)
    await db_session.flush()
    await register_dataset_classified_columns(
        db_session, tenant_id=DEFAULT_TENANT_ID, dataset_id=ds.id, column_names=["region"]
    )
    await db_session.commit()

    viewer_ctx = UserSecurityContext(
        user_id=seeded_users["viewer"]["id"],
        tenant_id=DEFAULT_TENANT_ID,
        username="viewer",
        email="v@example.com",
        roles=["viewer"],
        tier="viewer",
        capabilities=["chat:ask", "explorer:read_registered"],
        scopes={
            ds.id: {
                "domain": str(dom_id),
                "source": str(src.id),
                "row_mode": "all_rows",
                "columns": {"region": "allow"},
                "unclassified_columns": [],
            }
        },
        allowed_domain_ids=[dom_id],
    )
    bundle = await resolve_dataset_bundle(
        db_session,
        user_ctx=viewer_ctx,
        dataset_ref=str(ds.id),
        require_datasource_ready=False,
    )
    assert bundle.dataset.id == ds.id


async def test_r2_2_yaml_rebind_and_base_sql_invalidate_policies(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """R2 Item 2: YAML base_sql change requires admin and invalidates old policies/classified."""
    from app.core.errors import ForbiddenError
    from app.modules.semantic.repository import SemanticRepository
    from app.modules.semantic.yaml_io import import_yaml_bundle

    dom = await db_session.get(Domain, seeded_users["viewer"]["domain_id"])
    src = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name="yaml_dw",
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
        domain_id=dom.id,
        datasource_id=src.id,
        code="yaml_orders",
        name="YAML Orders",
        source_schema="public",
        source_table="orders",
        base_sql="SELECT * FROM public.orders WHERE active = 1",
        columns_json=[{"name": "region"}],
        is_active=True,
    )
    db_session.add(ds)
    await db_session.flush()
    state = await db_session.get(AccessState, DEFAULT_TENANT_ID)
    cfg = Config.model_validate(state.config or {})
    cfg.data_groups["yaml_grp"] = DataGroup(
        id="yaml_grp",
        name="YAML 组",
        extra_datasets=[ds.id],
        overrides={str(ds.id): DatasetOverride(row_mode="all_rows", columns={"region": "allow"})},
    )
    cfg.known_columns[str(ds.id)] = ["region"]
    state.config = cfg.model_dump(mode="json")
    await db_session.commit()

    import yaml

    yaml_text = yaml.safe_dump(
        {
            "domain": {"code": dom.code, "name": dom.name},
            "datasets": [
                {
                    "code": "yaml_orders",
                    "name": "YAML Orders",
                    "source_schema": "public",
                    "source_table": "orders",
                    "base_sql": "SELECT * FROM public.orders",
                    "columns": [{"name": "region"}],
                }
            ],
        },
        allow_unicode=True,
    )
    analyst_ctx = UserSecurityContext(
        user_id=seeded_users["viewer"]["id"],
        tenant_id=DEFAULT_TENANT_ID,
        username="analyst",
        email="a@example.com",
        roles=["analyst"],
        capabilities=["semantic:manage"],
    )
    with pytest.raises(ForbiddenError):
        await import_yaml_bundle(
            SemanticRepository(db_session),
            yaml_text,
            tenant_id=DEFAULT_TENANT_ID,
            default_datasource_id=src.id,
            actor_ctx=analyst_ctx,
        )

    admin_ctx = UserSecurityContext(
        user_id=seeded_users["admin"]["id"],
        tenant_id=DEFAULT_TENANT_ID,
        username="admin",
        email="admin@example.com",
        roles=["admin"],
        capabilities=["governance:manage", "semantic:manage"],
    )
    await import_yaml_bundle(
        SemanticRepository(db_session),
        yaml_text,
        tenant_id=DEFAULT_TENANT_ID,
        default_datasource_id=src.id,
        actor_ctx=admin_ctx,
    )
    await db_session.refresh(state)
    new_cfg = Config.model_validate(state.config or {})
    assert ds.id not in new_cfg.data_groups["yaml_grp"].extra_datasets
    assert str(ds.id) not in new_cfg.data_groups["yaml_grp"].overrides
    assert new_cfg.known_columns[str(ds.id)] == []
    assert str(ds.id) in new_cfg.rebound_datasets


async def test_r2_3_tenant_scoped_fake_super_admin_role_ignored(
    db_session: AsyncSession,
) -> None:
    """R2 Item 3: A tenant-scoped role named 'super_admin' never grants platform super_admin."""
    from app.db.models import Role, UserRole

    t2 = Tenant(code="fake_sa_t", name="Fake SA", status="active")
    db_session.add(t2)
    await db_session.flush()
    fake_role = Role(tenant_id=t2.id, name="super_admin", scope="tenant", is_system=False)
    user = User(
        tenant_id=t2.id,
        username="spoof_sa",
        email="spoof@t2.local",
        display_name="Spoof",
        password_hash=hash_password("SpoofPass!2026"),
        is_active=True,
    )
    db_session.add_all([fake_role, user])
    await db_session.flush()
    db_session.add(UserRole(user_id=user.id, role_id=fake_role.id))
    await db_session.commit()

    repo = AuthRepository(db_session)
    assert await repo.get_user_roles(user.id, tenant_id=t2.id) == []
    assert await repo.has_platform_super_admin_role(user.id) is False


async def test_r2_4_missing_classified_inventory_fails_closed_for_admin(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """V3: Empty known_columns never locks out admin; sensitive dims stay in restricted columns."""
    from app.modules.access.engine import restricted_columns_by_dataset

    dom_id = seeded_users["viewer"]["domain_id"]
    src = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name="uninit_dw",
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
        code="uninit_tbl",
        name="Uninit",
        source_schema="public",
        source_table="uninit_orders",
        columns_json=[{"name": "secret_amount"}],
    )
    db_session.add(ds)
    await db_session.flush()
    db_session.add(
        Dimension(
            tenant_id=DEFAULT_TENANT_ID,
            dataset_id=ds.id,
            code="secret_amount",
            name="机密金额",
            column_expr="secret_amount",
            is_sensitive=True,
            is_active=True,
        )
    )
    await db_session.commit()

    state = await db_session.get(AccessState, DEFAULT_TENANT_ID)
    cfg = Config.model_validate(state.config or {})
    res = decision(ds, cfg, Membership(), ["admin"], has_admin_tier=True)
    assert res["columns"]["secret_amount"] == "allow"
    restricted = await restricted_columns_by_dataset(
        db_session, tenant_id=DEFAULT_TENANT_ID, dataset_ids=[ds.id]
    )
    assert "secret_amount" in restricted[ds.id]


def test_r2_5_audit_projection_redacts_physical_table_for_viewer() -> None:
    """R2 Item 5: Non-dev trace detail masks schema.table while keeping benign decimals/versions."""
    from app.modules.audit.projection import project_trace_detail

    trace = QueryTrace(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        request_id="req-v",
        user_id=uuid.uuid4(),
        access_stamp="s",
        question="[数据浏览预览] sandbox_u1.sales_pii_abc 增长 1.5% v2.0",
        track="explorer_preview",
        guard_status="pass",
        execution_status="completed",
        row_count=1,
        duration_ms=5,
        llm_call_count=0,
        is_recompute=False,
        created_at=datetime.now(tz=UTC),
    )
    viewer_out = project_trace_detail(
        trace, user_name="viewer", steps=[], egress_audits=[], include_dev=False
    )
    assert "sales_pii_abc" not in viewer_out.trace.question
    assert "1.5%" in viewer_out.trace.question
    assert "v2.0" in viewer_out.trace.question
    dev_out = project_trace_detail(
        trace, user_name="dev", steps=[], egress_audits=[], include_dev=True
    )
    assert "sandbox_u1.sales_pii_abc" in dev_out.trace.question


def test_r2_6_ast_column_cls_handles_qualified_expressions_and_parse_error() -> None:
    """R2 Item 6: Qualified/expression/unparseable column_expr enforce CLS under all_rows."""
    from app.modules.semantic.service import _dimension_cls_level

    scope = {
        "row_mode": "all_rows",
        "columns": {"customer_phone": "mask_partial", "secret_note": "deny", "city": "allow"},
        "unclassified_columns": [],
    }
    for expr, expected in (
        ("t.customer_phone", "mask_partial"),
        ("COALESCE(t.secret_note, city)", "deny"),
        ("public.orders.city", "allow"),
        ("SELECT ((( broken", "deny"),
    ):
        dim = Dimension(
            id=uuid.uuid4(),
            dataset_id=uuid.uuid4(),
            code="d",
            name="D",
            column_expr=expr,
        )
        assert _dimension_cls_level(dim, scope) == expected


def test_r2_7_three_layer_no_egress_and_qualified_dim_enum_strip() -> None:
    """R2 Item 7: Rules, goldens, catalog skip external on source_no_egress; expr dim stripped."""
    from app.db.models.semantic import BusinessRule, GoldenSQL, TableCatalogEntry
    from app.modules.semantic.embeddings.texts import (
        build_golden_document,
        build_rule_document,
        build_table_catalog_document,
    )

    dom = Domain(tenant_id=DEFAULT_TENANT_ID, code="d7", name="D7", no_egress=False, is_active=True)
    ds = Dataset(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom.id,
        datasource_id=uuid.uuid4(),
        code="ds7",
        name="DS7",
        source_schema="public",
        source_table="t7",
        no_egress=False,
        is_active=True,
    )
    rule = BusinessRule(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom.id,
        dataset_id=ds.id,
        title="R",
        rule_text="body",
        rule_type="filter",
        is_active=True,
    )
    golden = GoldenSQL(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        dataset_id=ds.id,
        question="q",
        sql_text="SELECT 1",
        is_verified=True,
        status="verified",
    )
    entry = TableCatalogEntry(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom.id,
        datasource_id=ds.datasource_id,
        schema_name="public",
        table_name="t7",
        is_active=True,
        no_egress=False,
    )
    r_doc = build_rule_document(rule, ds=ds, domain=dom, source_no_egress=True, for_external=True)
    g_doc = build_golden_document(
        golden, ds=ds, domain=dom, source_no_egress=True, for_external=True
    )
    assert r_doc.skip_reason == "no_egress_policy"
    assert g_doc.skip_reason == "no_egress_policy"
    assert (
        build_table_catalog_document(
            entry, domain=dom, ds=ds, source_no_egress=True, for_external=True
        ).skip_reason
        == "no_egress_policy"
    )
    dim = Dimension(
        id=uuid.uuid4(),
        dataset_id=ds.id,
        code="d_expr",
        name="DExpr",
        column_expr="UPPER(t7.secret_col)",
        value_mode="enum",
        enum_values_json=["TOP_SECRET_ENUM"],
        is_active=True,
    )
    local_doc = build_dimension_document(
        dim, ds=ds, domain=dom, restricted_cols={"secret_col"}, for_external=False
    )
    assert "TOP_SECRET_ENUM" not in local_doc.text


async def test_r2_9_logout_acquires_user_lock(
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    """R2 Item 9: AuthService.logout locks the user row before revoking refresh tokens."""
    from unittest.mock import AsyncMock

    from app.modules.auth.service import AuthService

    repo = AuthRepository(db_session)
    now = datetime.now(tz=UTC)
    tok = RefreshToken(
        tenant_id=DEFAULT_TENANT_ID,
        user_id=seeded_users["viewer"]["id"],
        token_hash=hash_refresh_token("logout-raw"),
        expires_at=now + timedelta(days=1),
    )
    db_session.add(tok)
    await db_session.commit()

    spy = AsyncMock(wraps=repo.lock_user)
    repo.lock_user = spy  # type: ignore[method-assign]
    svc = AuthService(repo, test_settings)
    await svc.logout(raw_refresh_token="logout-raw")
    spy.assert_awaited_once_with(seeded_users["viewer"]["id"])


async def test_r2_11_dashboard_audit_records_denied_and_error_outcomes(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """R2 Item 11: _audit_dashboard_op distinguishes success, denied, and error outcomes."""
    from types import SimpleNamespace

    from app.modules.dashboards.router import _audit_dashboard_op

    view = SimpleNamespace(
        ctx=UserSecurityContext(
            user_id=seeded_users["viewer"]["id"],
            tenant_id=DEFAULT_TENANT_ID,
            username="viewer",
            email="v@example.com",
            roles=["viewer"],
        ),
        domain=SimpleNamespace(id=seeded_users["viewer"]["domain_id"]),
        db=db_session,
    )
    await _audit_dashboard_op(view, "筛选选项", 0.0, 0, "LAYOUT_STALE")
    await _audit_dashboard_op(view, "导出", 0.0, 0, "RESULT_EXPIRED")
    await _audit_dashboard_op(view, "查询", 0.0, 0, "RuntimeError")
    await _audit_dashboard_op(view, "查询", 0.0, 3, None)

    traces = list(
        await db_session.scalars(
            select(QueryTrace)
            .where(QueryTrace.track == "dashboard")
            .order_by(QueryTrace.created_at.asc())
        )
    )
    statuses = {t.error_code: t.execution_status for t in traces}
    assert statuses["LAYOUT_STALE"] == "denied"
    assert statuses["RESULT_EXPIRED"] == "denied"
    assert statuses["RuntimeError"] == "error"
    assert statuses[None] == "success"


async def test_r3_1_single_role_snapshot_and_forced_delegation_strip(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """R3 Item 1: Single role snapshot + unconditional delegation strip + mgmt consistency."""
    from app.db.models import Role, UserRole
    from app.modules.access.engine import build_context
    from app.modules.access.management import _get_user_roles_map

    repo = AuthRepository(db_session)
    t2 = Tenant(code="r3_deleg", name="R3 Deleg", status="active")
    db_session.add(t2)
    await db_session.flush()
    fake_sa = Role(tenant_id=t2.id, name="super_admin", scope="tenant", is_system=False)
    db_session.add(fake_sa)
    await db_session.flush()
    user = await db_session.get(User, seeded_users["admin"]["id"])
    home_t = await db_session.get(Tenant, DEFAULT_TENANT_ID)

    # Single-query snapshot
    names, is_super = await repo.get_role_snapshot(user.id, tenant_id=DEFAULT_TENANT_ID)
    assert "admin" in names
    assert is_super is False

    # Unconditional delegation strip even when roles does NOT contain super_admin
    ctx = await build_context(
        db_session, user, ["admin", "analyst"], home_tenant=home_t, acting_tenant=t2
    )
    assert ctx.roles == ["super_admin"]
    assert ctx.capabilities == ["governance:manage", "platform:manage_tenants"]
    assert ctx.scopes == {}

    # Management role map excludes tenant-scoped fake super_admin identically to AuthRepository
    u2 = User(
        tenant_id=t2.id,
        username="r3_u2",
        email="r3_u2@t2.local",
        display_name="R3 U2",
        password_hash=hash_password("Pass!2026"),
        is_active=True,
    )
    db_session.add(u2)
    await db_session.flush()
    db_session.add(UserRole(user_id=u2.id, role_id=fake_sa.id))
    await db_session.commit()
    role_map = await _get_user_roles_map(db_session, t2.id, [u2.id])
    assert role_map[u2.id] == []


def test_r3_2_audit_projection_redacts_quoted_cjk_hyphen_and_bare_tables() -> None:
    """R3 Item 2: _redact_physical_refs covers quoted, CJK, hyphenated, and bare tables."""
    from app.modules.audit.projection import _redact_physical_refs

    sample = (
        "[数据浏览预览] raw_sandbox_tbl "
        'SELECT * FROM "业务-库"."销售_明细" JOIN `sec-db`.`订单表` '
        "JOIN [dbo].[客户-信息] WHERE rate = 1.5 AND ver = v2.0"
    )
    out = _redact_physical_refs(sample)
    assert "raw_sandbox_tbl" not in out
    assert "销售_明细" not in out
    assert "订单表" not in out
    assert "客户-信息" not in out
    assert "1.5" in out
    assert "v2.0" in out


async def test_r3_3_missing_scope_fail_closed_expr_change_and_entities_cls(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """R3 Item 3: Missing scope strips examples; expr change clears enums; entities AST CLS."""
    from app.modules.nl2sql.entities import hide_candidates
    from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle
    from app.modules.query_guard.contracts import CLSRule
    from app.modules.semantic.repository import SemanticRepository
    from app.modules.semantic.schemas import DimensionUpdate
    from app.modules.semantic.service import SemanticService

    ds_id = uuid.uuid4()
    dim = Dimension(
        id=uuid.uuid4(),
        dataset_id=ds_id,
        code="p",
        name="P",
        column_expr="UPPER(t.phone_num)",
        value_mode="enum",
        enum_values_json=["13800001111"],
        synonyms_json=["vip=13800001111", "电话"],
        metadata_json={"sample": "13800001111"},
    )
    empty_scope_ctx = UserSecurityContext(
        user_id=uuid.uuid4(),
        username="u",
        email="u@example.com",
        roles=["viewer"],
        scopes={},
    )
    scrubbed = scrub_examples(dim, empty_scope_ctx)
    assert scrubbed.enum_values_json == []
    assert scrubbed.metadata_json == {}
    assert scrubbed.is_sensitive is True
    assert scrubbed.synonyms_json == ["电话"]

    dom = await db_session.get(Domain, seeded_users["viewer"]["domain_id"])
    src = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name="ent_dw",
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
        domain_id=dom.id,
        datasource_id=src.id,
        code="ent_ds",
        name="Ent DS",
        source_schema="public",
        source_table="ent_tbl",
        columns_json=[{"name": "phone_num"}, {"name": "city"}],
        is_active=True,
    )
    db_session.add(ds)
    await db_session.flush()
    bundle = ResolvedDatasetBundle(
        domain=dom,
        dataset=ds,
        datasource=src,
        dialect="postgres",
        rls_rules=[],
        cls_rules=[CLSRule(column_name="phone_num", action="mask_partial")],
        mapped=True,
    )
    assert hide_candidates(bundle, dim) is True

    # Updating column_expr clears stale enum cache
    db_dim = Dimension(
        tenant_id=DEFAULT_TENANT_ID,
        dataset_id=ds.id,
        code="dim_expr_upd",
        name="Dim Upd",
        column_expr="city",
        value_mode="enum",
        enum_values_json=["Shanghai"],
        metadata_json={"enum_items": [{"code": "Shanghai", "label": "上海"}]},
        is_active=True,
    )
    db_session.add(db_dim)
    await db_session.commit()
    admin_ctx = UserSecurityContext(
        user_id=seeded_users["admin"]["id"],
        tenant_id=DEFAULT_TENANT_ID,
        username="admin",
        email="admin@example.com",
        roles=["admin"],
        capabilities=["governance:manage", "semantic:manage"],
        allowed_domain_ids=[dom.id],
    )
    updated = await SemanticService(SemanticRepository(db_session)).update_dimension(
        db_dim.id, DimensionUpdate(column_expr="region"), admin_ctx
    )
    assert updated.enum_values_json == []
    assert "enum_items" not in (updated.metadata_json or {})


async def test_r3_4_mixed_scope_with_no_egress_never_calls_external_embedding(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """R3 Item 4: Mixed candidates with any no_egress target call external embedder 0 times."""
    from unittest.mock import AsyncMock

    from app.db.models.semantic import SemanticEmbedding
    from app.modules.semantic.embeddings.config import EmbeddingProfile
    from app.modules.semantic.retrieval import hybrid_search
    from app.modules.semantic.schemas import SemanticSearchRequest

    dom = await db_session.get(Domain, seeded_users["viewer"]["domain_id"])
    src = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name="mix_dw",
        engine_type="postgres",
        credentials_encrypted="x",
        encryption_key_version=1,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    db_session.add(src)
    await db_session.flush()
    ds_open = Dataset(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom.id,
        datasource_id=src.id,
        code="mix_open",
        name="Open DS",
        source_schema="public",
        source_table="open_tbl",
        no_egress=False,
        is_active=True,
    )
    ds_locked = Dataset(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom.id,
        datasource_id=src.id,
        code="mix_locked",
        name="Locked DS",
        source_schema="public",
        source_table="locked_tbl",
        no_egress=True,
        is_active=True,
    )
    db_session.add_all([ds_open, ds_locked])
    await db_session.flush()
    db_session.add(
        SemanticEmbedding(
            tenant_id=DEFAULT_TENANT_ID,
            entity_type="dataset",
            entity_id=ds_open.id,
            domain_id=dom.id,
            dataset_id=ds_open.id,
            provider="openai_compatible",
            model_name="bge-ext",
            model_version="v1",
            dimension=3,
            content_hash="abc",
            status="ready",
            no_egress=False,
            is_sensitive=False,
            embedding=[0.1, 0.2, 0.3],
        )
    )
    await db_session.commit()

    ext_provider = MagicMock()
    ext_provider.profile = EmbeddingProfile(
        provider="siliconflow",
        endpoint_url="https://api.example.com/v1/embeddings",
        model_name="bge-ext",
        model_version="v1",
        dimension=3,
        send_dimensions_param=False,
        allow_external=True,
        is_external_endpoint=True,
        timeout_seconds=10.0,
        batch_size=16,
        max_retries=0,
        api_key_source="EMBEDDING_API_KEY",
    )
    ext_provider.embed_texts = AsyncMock(return_value=[[0.1, 0.2, 0.3]])

    resp = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="敏感问题", entity_types=["dataset"], top_k=5),
        tenant_id=DEFAULT_TENANT_ID,
        allowed_domain_ids={dom.id},
        allowed_datasource_ids={src.id},
        embedding_provider=ext_provider,
    )
    assert resp.degradation_reason == "NO_EGRESS_POLICY"
    assert ext_provider.embed_texts.await_count == 0


async def test_r3_6_logout_revokes_entire_rotation_chain_and_suspend_locks_users(
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
    test_settings: Settings,
) -> None:
    """R3 Item 6: Logout with old token + sid revokes rotated child; suspend locks users."""
    from app.modules.auth.service import AuthService
    from app.modules.tenants.repository import TenantRepository

    repo = AuthRepository(db_session)
    now = datetime.now(tz=UTC)
    uid = seeded_users["viewer"]["id"]
    h1 = hash_refresh_token("tok-v1")
    h2 = hash_refresh_token("tok-v2")
    t1 = RefreshToken(
        tenant_id=DEFAULT_TENANT_ID,
        user_id=uid,
        token_hash=h1,
        replaced_by_hash=h2,
        expires_at=now + timedelta(days=1),
        revoked_at=now,
    )
    t2 = RefreshToken(
        tenant_id=DEFAULT_TENANT_ID,
        user_id=uid,
        token_hash=h2,
        expires_at=now + timedelta(days=1),
    )
    db_session.add_all([t1, t2])
    await db_session.commit()

    await AuthService(repo, test_settings).logout(raw_refresh_token="tok-v1", sid=t1.id)
    await db_session.refresh(t2)
    assert t2.revoked_at is not None

    # Tenant suspend bulk revoke executes user locking + revokes remaining active tokens
    t3 = RefreshToken(
        tenant_id=DEFAULT_TENANT_ID,
        user_id=uid,
        token_hash=hash_refresh_token("tok-v3"),
        expires_at=now + timedelta(days=1),
    )
    db_session.add(t3)
    await db_session.commit()
    revoked_count = await TenantRepository(db_session).revoke_all_tenant_refresh_tokens(
        DEFAULT_TENANT_ID
    )
    await db_session.commit()
    assert revoked_count >= 1
    await db_session.refresh(t3)
    assert t3.revoked_at is not None


async def test_r3_7_chat_export_does_not_record_success_on_serialization_error(
    db_session: AsyncSession,
    seeded_users: dict[str, dict[str, object]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R3 Item 7: Chat export records outcome=error (never success) when serialization fails."""
    import app.modules.chat.service as chat_svc_mod

    sess = ChatSession(
        tenant_id=DEFAULT_TENANT_ID,
        user_id=seeded_users["admin"]["id"],
        title="ser_err",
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
            "columns": ["c1"],
            "rows": [["v1"]],
        },
    )
    db_session.add(msg)
    await db_session.commit()

    def _boom(*args: object, **kwargs: object) -> str:
        raise RuntimeError("boom serialization")

    monkeypatch.setattr(chat_svc_mod, "_safe_csv_cell", _boom)
    svc = ChatService(repo=ChatRepository(db_session), connector_resolver=MagicMock())
    with pytest.raises(RuntimeError, match="boom serialization"):
        await svc.export_message_result(msg.id, admin_ctx, output_format="csv")

    traces = list(await db_session.scalars(select(QueryTrace).where(QueryTrace.track == "export")))
    assert len(traces) == 1
    assert traces[0].execution_status == "error"
    assert traces[0].error_code == "RuntimeError"


def test_qa_h5_mixed_quote_and_three_part_redaction() -> None:
    """QA H5: Mixed-quote and 3-part qualified names never leave '.orders' residue."""
    from app.modules.audit.projection import _redact_physical_refs

    cases = [
        'FROM "public".orders WHERE 1=1',
        "FROM `public`.orders WHERE 1=1",
        'FROM public."orders" WHERE 1=1',
        'FROM "public"."orders" WHERE 1=1',
        "FROM [public].orders WHERE 1=1",
        'FROM cat."public".orders WHERE 1=1',
    ]
    for raw in cases:
        masked = _redact_physical_refs(raw)
        assert ".orders" not in masked, f"leaked in: {masked}"
        assert '."orders"' not in masked, f"leaked in: {masked}"
        assert "orders" not in masked, f"leaked in: {masked}"
        assert "[数据表]" in masked


async def test_qa_h6_multi_hit_clarification_filters_denied_dimension(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """QA H6: Multi-hit clarification never leaks CLS-denied dimension name/code/binding."""
    from app.modules.nl2sql.entities import resolve_entities
    from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle
    from app.modules.query_guard.contracts import CLSRule

    dom = await db_session.get(Domain, seeded_users["viewer"]["domain_id"])
    src = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name="qa_h6_dw",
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
        domain_id=dom.id,
        datasource_id=src.id,
        code="qa_h6_ds",
        name="QA H6 DS",
        source_schema="public",
        source_table="qa_h6_tbl",
        columns_json=[{"name": "region"}, {"name": "customer_phone"}],
        is_active=True,
    )
    db_session.add(ds)
    await db_session.flush()
    d_open = Dimension(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        dataset_id=ds.id,
        code="public_label",
        name="公开标签",
        column_expr="region",
        value_mode="enum",
        enum_values_json=["华东"],
        is_active=True,
    )
    d_denied = Dimension(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        dataset_id=ds.id,
        code="private_label",
        name="私密手机标签",
        column_expr="customer_phone",
        value_mode="enum",
        enum_values_json=["华东"],
        is_active=True,
    )
    d_open2 = Dimension(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        dataset_id=ds.id,
        code="public_label_2",
        name="公开备注标签",
        column_expr="region",
        value_mode="enum",
        enum_values_json=["华东"],
        is_active=True,
    )
    bundle = ResolvedDatasetBundle(
        domain=dom,
        dataset=ds,
        datasource=src,
        dialect="postgres",
        dimensions=[d_open, d_denied, d_open2],
        rls_rules=[],
        cls_rules=[CLSRule(column_name="customer_phone", action="deny")],
        mapped=True,
    )
    res = await resolve_entities(db_session, bundle, "查华东销售额", [], [])
    assert res.card is not None
    payload = res.card.model_dump_json()
    assert "private_label" not in payload
    assert "私密手机标签" not in payload
    assert "customer_phone" not in payload
    assert "public_label" in payload
    assert "public_label_2" in payload

    # When only 1 open dim remains alongside 1 denied dim, no clarification leaks the denied dim
    bundle_single = ResolvedDatasetBundle(
        domain=dom,
        dataset=ds,
        datasource=src,
        dialect="postgres",
        dimensions=[d_open, d_denied],
        rls_rules=[],
        cls_rules=[CLSRule(column_name="customer_phone", action="deny")],
        mapped=True,
    )
    res_single = await resolve_entities(db_session, bundle_single, "查华东销售额", [], [])
    assert res_single.card is None


async def test_qa_h7_domain_dataset_mismatch_and_no_egress_blocks_embedding_and_llm(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """QA H7: Open+no_egress & no_egress+open mismatches reject with 0 external calls."""
    from unittest.mock import AsyncMock

    from app.core.errors import NotFoundError
    from app.modules.nl2sql.policy_loader import resolve_dataset_bundle
    from app.modules.semantic.embeddings.config import EmbeddingProfile
    from app.modules.semantic.retrieval import hybrid_search
    from app.modules.semantic.schemas import SemanticSearchRequest

    dom_open = Domain(
        tenant_id=DEFAULT_TENANT_ID, code="dom_open_qa", name="Open Dom", no_egress=False
    )
    dom_locked = Domain(
        tenant_id=DEFAULT_TENANT_ID, code="dom_lock_qa", name="Locked Dom", no_egress=True
    )
    src = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name="qa_h7_dw",
        engine_type="postgres",
        credentials_encrypted="x",
        encryption_key_version=1,
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    db_session.add_all([dom_open, dom_locked, src])
    await db_session.flush()
    ds_open = Dataset(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom_open.id,
        datasource_id=src.id,
        code="ds_open_qa",
        name="Open DS",
        source_schema="public",
        source_table="open_qa_tbl",
        no_egress=False,
        is_active=True,
    )
    ds_locked = Dataset(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom_locked.id,
        datasource_id=src.id,
        code="ds_lock_qa",
        name="Locked DS",
        source_schema="public",
        source_table="lock_qa_tbl",
        no_egress=True,
        is_active=True,
    )
    db_session.add_all([ds_open, ds_locked])
    await db_session.commit()

    admin_ctx = UserSecurityContext(
        user_id=seeded_users["admin"]["id"],
        tenant_id=DEFAULT_TENANT_ID,
        username="admin",
        email="admin@example.com",
        roles=["admin"],
        tier="admin",
        capabilities=["chat:ask", "governance:manage"],
        allowed_domain_ids=[dom_open.id, dom_locked.id],
        scopes={
            ds_open.id: {
                "domain": str(dom_open.id),
                "source": str(src.id),
                "row_mode": "all_rows",
                "columns": {},
                "unclassified_columns": [],
            },
            ds_locked.id: {
                "domain": str(dom_locked.id),
                "source": str(src.id),
                "row_mode": "all_rows",
                "columns": {},
                "unclassified_columns": [],
            },
        },
    )

    # Inverted mismatch: locked domain B + open dataset A MUST fail closed in policy_loader
    with pytest.raises(NotFoundError):
        await resolve_dataset_bundle(
            db_session,
            user_ctx=admin_ctx,
            domain_id=dom_locked.id,
            dataset_id=ds_open.id,
            require_datasource_ready=False,
        )

    # Mixed candidates call external embedding 0 times
    ext_provider = MagicMock()
    ext_provider.profile = EmbeddingProfile(
        provider="siliconflow",
        endpoint_url="https://api.example.com/v1/embeddings",
        model_name="bge-qa",
        model_version="v1",
        dimension=3,
        send_dimensions_param=False,
        allow_external=True,
        is_external_endpoint=True,
        timeout_seconds=10.0,
        batch_size=16,
        max_retries=0,
        api_key_source="EMBEDDING_API_KEY",
    )
    ext_provider.embed_texts = AsyncMock(return_value=[[0.1, 0.2, 0.3]])
    resp = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="敏感问题", entity_types=["dataset"], top_k=5),
        tenant_id=DEFAULT_TENANT_ID,
        allowed_domain_ids={dom_open.id, dom_locked.id},
        allowed_datasource_ids={src.id},
        embedding_provider=ext_provider,
    )
    assert resp.degradation_reason == "NO_EGRESS_POLICY"
    assert ext_provider.embed_texts.await_count == 0


async def test_qa_m2_dashboard_audit_persists_result_expired_as_denied(
    db_session: AsyncSession, seeded_users: dict[str, dict[str, object]]
) -> None:
    """QA M2: dashboard audit() persists RESULT_EXPIRED & LAYOUT_STALE as denied."""
    from types import SimpleNamespace

    from app.modules.dashboards.router import audit

    ds_id = uuid.uuid4()
    view = SimpleNamespace(
        ctx=UserSecurityContext(
            user_id=seeded_users["viewer"]["id"],
            tenant_id=DEFAULT_TENANT_ID,
            username="viewer",
            email="v@example.com",
            roles=["viewer"],
        ),
        bundles={ds_id: SimpleNamespace(datasource=SimpleNamespace(id=uuid.uuid4()))},
        db=db_session,
    )
    card = SimpleNamespace(dataset_id=ds_id)
    await audit(view, card, "查询", 0.0, 0, "RESULT_EXPIRED")
    await audit(view, card, "导出", 0.0, 0, "UnicodeEncodeError")
    await audit(view, card, "导出", 0.0, 2, None)

    traces = list(
        await db_session.scalars(select(QueryTrace).where(QueryTrace.dataset_id == ds_id))
    )
    by_err = {t.error_code: t.execution_status for t in traces}
    assert by_err["RESULT_EXPIRED"] == "denied"
    assert by_err["UnicodeEncodeError"] == "error"
    assert by_err[None] == "success"
