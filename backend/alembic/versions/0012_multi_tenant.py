"""Introduce multi-tenant SaaS isolation across all core and PR #14-#18 tables.

Revision ID: 0012_multi_tenant
Revises: 0011_access_v2
Create Date: 2026-12-29 14:00:00
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012_multi_tenant"
down_revision = "0011_access_v2"
branch_labels = None
depends_on = None

DEFAULT_TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
DEFAULT_TENANT_CODE = "default"
DEFAULT_TENANT_NAME = "默认租户"

JSON_TYPE = sa.JSON().with_variant(JSONB(), "postgresql")

# (table_name, ondelete_action)
TENANT_SCOPED_TABLES: tuple[tuple[str, str], ...] = (
    ("users", "RESTRICT"),
    ("refresh_tokens", "CASCADE"),
    ("datasources", "RESTRICT"),
    ("uploaded_files", "CASCADE"),
    ("domains", "RESTRICT"),
    ("datasets", "CASCADE"),
    ("metrics", "CASCADE"),
    ("dimensions", "CASCADE"),
    ("dimension_value_entries", "CASCADE"),
    ("business_rules", "CASCADE"),
    ("golden_sqls", "CASCADE"),
    ("domain_permissions", "CASCADE"),
    ("rls_policies", "CASCADE"),
    ("cls_policies", "CASCADE"),
    ("chat_sessions", "CASCADE"),
    ("query_traces", "RESTRICT"),
    ("llm_egress_audits", "RESTRICT"),
    ("user_feedbacks", "CASCADE"),
    ("eval_datasets", "CASCADE"),
    ("eval_runs", "CASCADE"),
    # PR #14 ~ #18 tables (excluding access_state / access_changes which rebuild PKs below)
    ("semantic_embedding_profiles", "CASCADE"),
    ("semantic_embeddings", "CASCADE"),
    ("table_catalog_entries", "CASCADE"),
    ("domain_dashboards", "CASCADE"),
    ("domain_dashboard_cards", "CASCADE"),
)

COMPOSITE_INDEXES: tuple[tuple[str, str, list[str]], ...] = (
    ("ix_users_tenant_active", "users", ["tenant_id", "is_active"]),
    ("ix_refresh_tokens_tenant_revoked", "refresh_tokens", ["tenant_id", "revoked_at"]),
    (
        "ix_uploaded_files_tenant_owner_status",
        "uploaded_files",
        ["tenant_id", "owner_id", "status"],
    ),
    ("ix_datasets_tenant_datasource", "datasets", ["tenant_id", "datasource_id"]),
    ("ix_metrics_tenant_status", "metrics", ["tenant_id", "status"]),
    ("ix_dimensions_tenant_value_mode", "dimensions", ["tenant_id", "value_mode"]),
    ("ix_dim_val_entries_tenant_dim", "dimension_value_entries", ["tenant_id", "dimension_id"]),
    ("ix_business_rules_tenant_active", "business_rules", ["tenant_id", "is_active"]),
    ("ix_golden_sqls_tenant_verified", "golden_sqls", ["tenant_id", "is_verified"]),
    (
        "ix_domain_permissions_tenant_subject",
        "domain_permissions",
        ["tenant_id", "subject_type", "subject_id"],
    ),
    (
        "ix_rls_policies_tenant_dataset_active",
        "rls_policies",
        ["tenant_id", "dataset_id", "is_active"],
    ),
    (
        "ix_cls_policies_tenant_dataset_active",
        "cls_policies",
        ["tenant_id", "dataset_id", "is_active"],
    ),
    (
        "ix_chat_sessions_tenant_user_updated",
        "chat_sessions",
        ["tenant_id", "user_id", "updated_at"],
    ),
    ("ix_query_traces_tenant_created", "query_traces", ["tenant_id", "created_at"]),
    ("ix_query_traces_tenant_user", "query_traces", ["tenant_id", "user_id"]),
    ("ix_llm_egress_audits_tenant_created", "llm_egress_audits", ["tenant_id", "created_at"]),
    ("ix_user_feedbacks_tenant_created", "user_feedbacks", ["tenant_id", "created_at"]),
    (
        "ix_eval_runs_tenant_dataset_status",
        "eval_runs",
        ["tenant_id", "eval_dataset_id", "status"],
    ),
    (
        "ix_semantic_emb_tenant_profile_status",
        "semantic_embeddings",
        ["tenant_id", "model_name", "model_version", "dimension", "status", "entity_type"],
    ),
    (
        "ix_table_catalog_tenant_ds_active",
        "table_catalog_entries",
        ["tenant_id", "datasource_id", "is_active"],
    ),
    (
        "ix_domain_dashboard_cards_tenant_dashboard",
        "domain_dashboard_cards",
        ["tenant_id", "dashboard_id"],
    ),
)

# (table, old_cols, old_uq_fallback_name, new_uq_name)
UNIQUE_REWRITES: tuple[tuple[str, tuple[str, ...], str, str], ...] = (
    ("datasources", ("name",), "uq_datasources_name", "uq_datasources_tenant_name"),
    ("domains", ("code",), "uq_domains_code", "uq_domains_tenant_code"),
    ("eval_datasets", ("name",), "uq_eval_datasets_name", "uq_eval_datasets_tenant_name"),
    (
        "semantic_embedding_profiles",
        ("model_name", "model_version", "dimension"),
        "uq_semantic_emb_profile",
        "uq_semantic_emb_profile",
    ),
    (
        "semantic_embeddings",
        ("entity_type", "entity_id", "model_name", "model_version", "dimension"),
        "uq_semantic_emb_entity_profile",
        "uq_semantic_emb_entity_profile",
    ),
    (
        "table_catalog_entries",
        ("datasource_id", "schema_name", "table_name"),
        "uq_table_catalog_ds_schema_table",
        "uq_table_catalog_ds_schema_table",
    ),
    (
        "domain_dashboards",
        ("domain_id",),
        "uq_domain_dashboards_domain_id",
        "uq_domain_dashboards_tenant_domain",
    ),
    (
        "domain_dashboard_cards",
        ("dashboard_id", "position"),
        "uq_domain_dashboard_cards_dashboard_id",
        "uq_domain_dashboard_cards_tenant_pos",
    ),
)


def _find_unique_constraints(
    conn: sa.Connection, table_name: str, column_names: tuple[str, ...]
) -> list[str]:
    insp = sa.inspect(conn)
    target = list(column_names)
    names: list[str] = []
    for uq in insp.get_unique_constraints(table_name):
        cols = list(uq.get("column_names") or [])
        if cols == target and uq.get("name"):
            names.append(str(uq["name"]))
    return names


def _parse_json_obj(raw: object) -> dict[str, object]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    return {}


def _parse_dt(raw: object) -> datetime | object:
    if isinstance(raw, str) and raw.strip():
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return raw


def upgrade() -> None:
    conn = op.get_bind()

    # 1. Create tenants table and idempotently seed default tenant
    op.create_table(
        "tenants",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="active"),
        sa.Column("plan", sa.String(length=32), nullable=False, server_default="standard"),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("quota_json", JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("settings_json", JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("code", name="uq_tenants_code"),
    )
    op.create_index("ix_tenants_code", "tenants", ["code"])
    op.create_index("ix_tenants_status", "tenants", ["status"])

    tenants_tbl = sa.table(
        "tenants",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("code", sa.String(64)),
        sa.column("name", sa.String(120)),
        sa.column("status", sa.String(24)),
        sa.column("plan", sa.String(32)),
        sa.column("is_default", sa.Boolean()),
        sa.column("quota_json", JSON_TYPE),
        sa.column("settings_json", JSON_TYPE),
    )
    existing_default = conn.execute(
        sa.select(tenants_tbl.c.id).where(
            sa.or_(
                tenants_tbl.c.id == DEFAULT_TENANT_ID,
                tenants_tbl.c.code == DEFAULT_TENANT_CODE,
            )
        )
    ).first()
    if existing_default is None:
        conn.execute(
            tenants_tbl.insert().values(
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

    # 2. Extend roles with scope and idempotently ensure platform super_admin role exists
    op.add_column(
        "roles",
        sa.Column("scope", sa.String(length=16), nullable=False, server_default="tenant"),
    )
    op.create_index("ix_roles_scope", "roles", ["scope"])

    roles_tbl = sa.table(
        "roles",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("name", sa.String(64)),
        sa.column("description", sa.String(255)),
        sa.column("scope", sa.String(16)),
        sa.column("is_system", sa.Boolean()),
    )
    existing_sa = conn.execute(
        sa.select(roles_tbl.c.id).where(roles_tbl.c.name == "super_admin")
    ).first()
    if existing_sa is None:
        conn.execute(
            roles_tbl.insert().values(
                id=uuid.uuid4(),
                name="super_admin",
                description="平台超级管理员（管理全部租户与平台级配置）",
                scope="platform",
                is_system=True,
            )
        )
    else:
        conn.execute(
            roles_tbl.update()
            .where(roles_tbl.c.name == "super_admin")
            .values(scope="platform", is_system=True)
        )

    # 3. Expand -> Backfill -> Contract tenant_id on all scoped tables
    for table_name, ondelete in TENANT_SCOPED_TABLES:
        op.add_column(table_name, sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=True))
        tbl = sa.table(table_name, sa.column("tenant_id", sa.Uuid(as_uuid=True)))
        conn.execute(
            tbl.update().where(tbl.c.tenant_id.is_(None)).values(tenant_id=DEFAULT_TENANT_ID)
        )

        fk_name = f"fk_{table_name}_tenant_id_tenants"
        with op.batch_alter_table(table_name) as batch_op:
            batch_op.alter_column("tenant_id", existing_type=sa.Uuid(as_uuid=True), nullable=False)
            batch_op.create_foreign_key(
                fk_name,
                "tenants",
                ["tenant_id"],
                ["id"],
                ondelete=ondelete,
            )
        op.create_index(f"ix_{table_name}_tenant_id", table_name, ["tenant_id"])

    # 4. Composite tenant indexes
    for idx_name, table_name, cols in COMPOSITE_INDEXES:
        op.create_index(idx_name, table_name, cols)

    # 5. Rewrite global unique constraints to tenant-scoped unique constraints
    for table_name, old_cols, _old_uq_name, new_uq_name in UNIQUE_REWRITES:
        existing_uqs = _find_unique_constraints(conn, table_name, old_cols)
        with op.batch_alter_table(table_name) as batch_op:
            for uq_name in existing_uqs:
                batch_op.drop_constraint(uq_name, type_="unique")
            batch_op.create_unique_constraint(new_uq_name, ["tenant_id", *old_cols])

    # Non-unique indexes to match ORM definitions
    existing_eval_idx = {idx["name"] for idx in sa.inspect(conn).get_indexes("eval_datasets")}
    if "ix_eval_datasets_name" not in existing_eval_idx:
        op.create_index("ix_eval_datasets_name", "eval_datasets", ["name"])
    existing_dash_idx = {idx["name"] for idx in sa.inspect(conn).get_indexes("domain_dashboards")}
    if "ix_domain_dashboards_domain_id" not in existing_dash_idx:
        op.create_index("ix_domain_dashboards_domain_id", "domain_dashboards", ["domain_id"])

    # 6. Rebuild access_state keyed by tenant_id (preserving existing row id=1 -> default tenant)
    existing_state_row = conn.execute(
        sa.text("SELECT revision, config FROM access_state WHERE id = 1")
    ).first()
    migrated_revision = int(existing_state_row[0]) if existing_state_row is not None else 0
    migrated_config = _parse_json_obj(existing_state_row[1]) if existing_state_row else {}

    op.drop_table("access_state")
    access_state_new = op.create_table(
        "access_state",
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("revision", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("config", JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
    )
    conn.execute(
        access_state_new.insert().values(
            tenant_id=DEFAULT_TENANT_ID,
            revision=migrated_revision,
            config=migrated_config,
        )
    )

    # 7. Rebuild access_changes with composite PK (tenant_id, revision)
    existing_changes = conn.execute(
        sa.text(
            "SELECT revision, actor, action, target, created_at, updated_at FROM access_changes"
        )
    ).all()
    op.drop_table("access_changes")
    access_changes_new = op.create_table(
        "access_changes",
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("revision", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("actor", sa.String(length=100), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_access_changes_tenant_created",
        "access_changes",
        ["tenant_id", "created_at"],
    )
    if existing_changes:
        conn.execute(
            access_changes_new.insert(),
            [
                {
                    "tenant_id": DEFAULT_TENANT_ID,
                    "revision": row[0],
                    "actor": row[1],
                    "action": row[2],
                    "target": row[3],
                    "created_at": _parse_dt(row[4]),
                    "updated_at": _parse_dt(row[5]),
                }
                for row in existing_changes
            ],
        )


def downgrade() -> None:
    conn = op.get_bind()

    # Safety checks: refuse destructive downgrade if multiple tenants, duplicate scoped keys,
    # or users whose sole role is super_admin exist.
    tenant_count = conn.execute(sa.text("SELECT COUNT(*) FROM tenants")).scalar_one()
    if tenant_count > 1:
        raise RuntimeError(
            "Cannot downgrade 0012_multi_tenant while more than 1 tenant exists in 'tenants'."
        )
    for table_name, old_cols, _, _ in UNIQUE_REWRITES:
        cols_sql = ", ".join(old_cols)
        dup = conn.execute(
            sa.text(
                f"SELECT {cols_sql} FROM {table_name} "  # noqa: S608
                f"GROUP BY {cols_sql} HAVING COUNT(*) > 1 LIMIT 1"
            )
        ).first()
        if dup is not None:
            raise RuntimeError(
                f"Cannot downgrade 0012_multi_tenant: duplicate {table_name}({cols_sql}) values."
            )

    sole_sa_users = conn.execute(
        sa.text(
            "SELECT COUNT(*) FROM users u "
            "WHERE EXISTS ("
            "  SELECT 1 FROM user_roles ur JOIN roles r ON r.id = ur.role_id "
            "  WHERE ur.user_id = u.id AND r.name = 'super_admin'"
            ") AND NOT EXISTS ("
            "  SELECT 1 FROM user_roles ur JOIN roles r ON r.id = ur.role_id "
            "  WHERE ur.user_id = u.id AND r.name <> 'super_admin'"
            ")"
        )
    ).scalar_one()
    if sole_sa_users > 0:
        raise RuntimeError(
            "Cannot downgrade 0012_multi_tenant while users exist whose only role is 'super_admin'. "
            "Assign a tenant role or remove those accounts before downgrading."
        )

    # Restore access_changes (global PK revision)
    existing_changes = conn.execute(
        sa.text(
            "SELECT revision, actor, action, target, created_at, updated_at FROM access_changes"
        )
    ).all()
    op.drop_index("ix_access_changes_tenant_created", table_name="access_changes")
    op.drop_table("access_changes")
    access_changes_old = op.create_table(
        "access_changes",
        sa.Column("revision", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("actor", sa.String(length=100), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    if existing_changes:
        conn.execute(
            access_changes_old.insert(),
            [
                {
                    "revision": row[0],
                    "actor": row[1],
                    "action": row[2],
                    "target": row[3],
                    "created_at": _parse_dt(row[4]),
                    "updated_at": _parse_dt(row[5]),
                }
                for row in existing_changes
            ],
        )

    # Restore access_state (global single row id=1)
    access_state_tbl = sa.table(
        "access_state",
        sa.column("tenant_id", sa.Uuid(as_uuid=True)),
        sa.column("revision", sa.BigInteger()),
        sa.column("config", JSON_TYPE),
    )
    existing_state = conn.execute(
        sa.select(access_state_tbl.c.revision, access_state_tbl.c.config).where(
            access_state_tbl.c.tenant_id == DEFAULT_TENANT_ID
        )
    ).first()
    if existing_state is None:
        existing_state = conn.execute(
            sa.select(access_state_tbl.c.revision, access_state_tbl.c.config).limit(1)
        ).first()
    restored_rev = int(existing_state[0]) if existing_state is not None else 0
    restored_cfg = _parse_json_obj(existing_state[1]) if existing_state else {}
    op.drop_table("access_state")
    access_state_old = op.create_table(
        "access_state",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("config", JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
    )
    conn.execute(
        access_state_old.insert().values(id=1, revision=restored_rev, config=restored_cfg)
    )

    existing_dash_idx = {idx["name"] for idx in sa.inspect(conn).get_indexes("domain_dashboards")}
    if "ix_domain_dashboards_domain_id" in existing_dash_idx:
        op.drop_index("ix_domain_dashboards_domain_id", table_name="domain_dashboards")
    existing_eval_idx = {idx["name"] for idx in sa.inspect(conn).get_indexes("eval_datasets")}
    if "ix_eval_datasets_name" in existing_eval_idx:
        op.drop_index("ix_eval_datasets_name", table_name="eval_datasets")

    for table_name, old_cols, old_uq_name, new_uq_name in reversed(UNIQUE_REWRITES):
        with op.batch_alter_table(table_name) as batch_op:
            batch_op.drop_constraint(new_uq_name, type_="unique")
            batch_op.create_unique_constraint(old_uq_name, list(old_cols))

    for idx_name, table_name, _ in reversed(COMPOSITE_INDEXES):
        op.drop_index(idx_name, table_name=table_name)

    for table_name, _ in reversed(TENANT_SCOPED_TABLES):
        op.drop_index(f"ix_{table_name}_tenant_id", table_name=table_name)
        fk_name = f"fk_{table_name}_tenant_id_tenants"
        with op.batch_alter_table(table_name) as batch_op:
            batch_op.drop_constraint(fk_name, type_="foreignkey")
            batch_op.drop_column("tenant_id")

    conn.execute(
        sa.text(
            "DELETE FROM user_roles WHERE role_id IN "
            "(SELECT id FROM roles WHERE name = 'super_admin')"
        )
    )
    conn.execute(sa.text("DELETE FROM roles WHERE name = 'super_admin'"))
    op.drop_index("ix_roles_scope", table_name="roles")
    with op.batch_alter_table("roles") as batch_op:
        batch_op.drop_column("scope")

    op.drop_index("ix_tenants_status", table_name="tenants")
    op.drop_index("ix_tenants_code", table_name="tenants")
    op.drop_table("tenants")
