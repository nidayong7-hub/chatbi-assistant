"""Simplify access control: drop V1 tables & users.attributes_json, tenant-scope roles.

Revision ID: 0013_simplify_access
Revises: 0012_multi_tenant
Create Date: 2026-12-29 21:00:00
"""

from __future__ import annotations

import json
import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0013_simplify_access"
down_revision = "0012_multi_tenant"
branch_labels = None
depends_on = None

DEFAULT_TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
JSON_TYPE = sa.JSON().with_variant(JSONB(), "postgresql")

DEPRECATED_ROLE_NAMES = (
    "data_steward",
    "developer",
    "engineer",
    "security_auditor",
    "auditor",
    "superadmin",
    "owner",
)

BUILTIN_TENANT_ROLES: tuple[tuple[str, str], ...] = (
    ("viewer", "业务用户（问数、看板、已授权数据集浏览、上传文件、本人链路摘要）"),
    ("analyst", "分析师（含业务用户全部能力 + 语义层读写与编辑 + 研发链路追踪）"),
    ("admin", "企业管理员（本租户全部功能 + 原始表浏览 + 未建模问数）"),
)


def _find_unique_names(conn: sa.Connection, table_name: str, cols: list[str]) -> list[str]:
    insp = sa.inspect(conn)
    names: list[str] = []
    for uq in insp.get_unique_constraints(table_name):
        if list(uq.get("column_names") or []) == cols and uq.get("name"):
            names.append(str(uq["name"]))
    return names


def _find_unique_indexes(conn: sa.Connection, table_name: str, cols: list[str]) -> list[str]:
    insp = sa.inspect(conn)
    names: list[str] = []
    for idx in insp.get_indexes(table_name):
        if idx.get("unique") and list(idx.get("column_names") or []) == cols and idx.get("name"):
            names.append(str(idx["name"]))
    return names


def _parse_json_obj(raw: object) -> dict[str, object]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    return {}


def upgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_tables = set(insp.get_table_names())

    # 1. Drop legacy V1 governance tables (order safe for FK deps).
    for table_name in ("cls_policies", "rls_policies", "domain_permissions"):
        if table_name in existing_tables:
            op.drop_table(table_name)

    # 2. Drop users.attributes_json column.
    user_cols = {c["name"] for c in insp.get_columns("users")}
    if "attributes_json" in user_cols:
        with op.batch_alter_table("users") as batch_op:
            batch_op.drop_column("attributes_json")

    # 3. Remove obsolete built-in / alias roles.
    roles_tbl = sa.table(
        "roles",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("name", sa.String(64)),
    )
    user_roles_tbl = sa.table(
        "user_roles",
        sa.column("role_id", sa.Uuid(as_uuid=True)),
    )
    obsolete_ids = list(
        conn.execute(
            sa.select(roles_tbl.c.id).where(roles_tbl.c.name.in_(DEPRECATED_ROLE_NAMES))
        ).scalars()
    )
    if obsolete_ids:
        conn.execute(user_roles_tbl.delete().where(user_roles_tbl.c.role_id.in_(obsolete_ids)))
        conn.execute(roles_tbl.delete().where(roles_tbl.c.id.in_(obsolete_ids)))

    # 4. Add tenant_id to roles and switch unique constraint from (name) to (tenant_id, name).
    op.add_column("roles", sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=True))
    roles_tid_tbl = sa.table(
        "roles",
        sa.column("tenant_id", sa.Uuid(as_uuid=True)),
    )
    conn.execute(
        roles_tid_tbl.update()
        .where(roles_tid_tbl.c.tenant_id.is_(None))
        .values(tenant_id=DEFAULT_TENANT_ID)
    )

    uq_names = _find_unique_names(conn, "roles", ["name"])
    uq_idx_names = _find_unique_indexes(conn, "roles", ["name"])
    with op.batch_alter_table("roles") as batch_op:
        for name in uq_names:
            batch_op.drop_constraint(name, type_="unique")
        for idx_name in uq_idx_names:
            batch_op.drop_index(idx_name)
        batch_op.alter_column("tenant_id", existing_type=sa.Uuid(as_uuid=True), nullable=False)
        batch_op.create_foreign_key(
            "fk_roles_tenant_id_tenants",
            "tenants",
            ["tenant_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_unique_constraint("uq_roles_tenant_name", ["tenant_id", "name"])

    role_indexes = {idx["name"] for idx in sa.inspect(conn).get_indexes("roles")}
    if "ix_roles_tenant_id" not in role_indexes:
        op.create_index("ix_roles_tenant_id", "roles", ["tenant_id"])
    if "ix_roles_name" not in role_indexes:
        op.create_index("ix_roles_name", "roles", ["name"])

    # 5. Ensure platform super_admin and per-tenant built-in roles exist cleanly.
    roles_full = sa.table(
        "roles",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("tenant_id", sa.Uuid(as_uuid=True)),
        sa.column("name", sa.String(64)),
        sa.column("description", sa.String(255)),
        sa.column("scope", sa.String(16)),
        sa.column("is_system", sa.Boolean()),
    )
    sa_exists = conn.execute(
        sa.select(roles_full.c.id).where(
            roles_full.c.tenant_id == DEFAULT_TENANT_ID,
            roles_full.c.name == "super_admin",
        )
    ).first()
    if sa_exists is None:
        conn.execute(
            roles_full.insert().values(
                id=uuid.uuid4(),
                tenant_id=DEFAULT_TENANT_ID,
                name="super_admin",
                description="平台超级管理员（专职平台租户管理）",
                scope="platform",
                is_system=True,
            )
        )
    else:
        conn.execute(
            roles_full.update()
            .where(roles_full.c.id == sa_exists[0])
            .values(
                description="平台超级管理员（专职平台租户管理）",
                scope="platform",
                is_system=True,
            )
        )

    tenants_tbl = sa.table("tenants", sa.column("id", sa.Uuid(as_uuid=True)))
    tenant_ids = list(conn.execute(sa.select(tenants_tbl.c.id)).scalars())
    for tid in tenant_ids:
        for role_name, role_desc in BUILTIN_TENANT_ROLES:
            exists = conn.execute(
                sa.select(roles_full.c.id).where(
                    roles_full.c.tenant_id == tid,
                    roles_full.c.name == role_name,
                )
            ).first()
            if exists is None:
                conn.execute(
                    roles_full.insert().values(
                        id=uuid.uuid4(),
                        tenant_id=tid,
                        name=role_name,
                        description=role_desc,
                        scope="tenant",
                        is_system=True,
                    )
                )
            else:
                conn.execute(
                    roles_full.update()
                    .where(roles_full.c.id == exists[0])
                    .values(description=role_desc, scope="tenant", is_system=True)
                )

    # 6. Normalize access_state.config to remove legacy V2 keys (orgs/operations/drafts/binding).
    state_tbl = sa.table(
        "access_state",
        sa.column("tenant_id", sa.Uuid(as_uuid=True)),
        sa.column("config", JSON_TYPE),
    )
    rows = conn.execute(sa.select(state_tbl.c.tenant_id, state_tbl.c.config)).all()
    for tid, raw_cfg in rows:
        cfg = _parse_json_obj(raw_cfg)
        clean_attrs = cfg.get("attributes") if isinstance(cfg.get("attributes"), dict) else {}
        raw_members = cfg.get("members") if isinstance(cfg.get("members"), dict) else {}
        clean_members: dict[str, dict[str, dict[str, list[str]]]] = {}
        for uid, entry in raw_members.items():
            if not isinstance(entry, dict):
                continue
            raw_vals = entry.get("values") if isinstance(entry.get("values"), dict) else {}
            clean_vals: dict[str, list[str]] = {}
            for k, v in raw_vals.items():
                if isinstance(v, list):
                    items = [str(x).strip() for x in v if str(x).strip()]
                elif v is not None and str(v).strip():
                    items = [str(v).strip()]
                else:
                    items = []
                if items:
                    clean_vals[str(k)] = items
            clean_members[str(uid)] = {"values": clean_vals}
        new_cfg = {
            "attributes": clean_attrs,
            "members": clean_members,
            "role_defs": cfg.get("role_defs") if isinstance(cfg.get("role_defs"), dict) else {},
            "policies": [],
        }
        conn.execute(
            state_tbl.update().where(state_tbl.c.tenant_id == tid).values(config=new_cfg)
        )


def downgrade() -> None:
    conn = op.get_bind()

    # Safety check: cannot restore globally unique roles.name if duplicates exist across tenants.
    dup = conn.execute(
        sa.text("SELECT name FROM roles GROUP BY name HAVING COUNT(*) > 1 LIMIT 1")
    ).first()
    if dup is not None:
        raise RuntimeError(
            f"Cannot downgrade 0013_simplify_access: duplicate role name '{dup[0]}' across tenants."
        )

    # 1. Restore roles global uniqueness and drop tenant_id.
    role_indexes = {idx["name"] for idx in sa.inspect(conn).get_indexes("roles")}
    if "ix_roles_tenant_id" in role_indexes:
        op.drop_index("ix_roles_tenant_id", table_name="roles")
    with op.batch_alter_table("roles") as batch_op:
        batch_op.drop_constraint("uq_roles_tenant_name", type_="unique")
        batch_op.drop_constraint("fk_roles_tenant_id_tenants", type_="foreignkey")
        batch_op.drop_column("tenant_id")
    role_indexes = {idx["name"] for idx in sa.inspect(conn).get_indexes("roles")}
    if "ix_roles_name" in role_indexes:
        op.drop_index("ix_roles_name", table_name="roles")
    op.create_index("ix_roles_name", "roles", ["name"], unique=True)

    # Restore legacy data_steward and developer role rows.
    roles_full = sa.table(
        "roles",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("name", sa.String(64)),
        sa.column("description", sa.String(255)),
        sa.column("scope", sa.String(16)),
        sa.column("is_system", sa.Boolean()),
    )
    for rname, rdesc in (
        ("data_steward", "数据管家（语义口径治理与审核）"),
        ("developer", "平台研发（可检视本租户 Langfuse 全链路 Trace 与 DLP 审计）"),
    ):
        if conn.execute(sa.select(roles_full.c.id).where(roles_full.c.name == rname)).first() is None:
            conn.execute(
                roles_full.insert().values(
                    id=uuid.uuid4(),
                    name=rname,
                    description=rdesc,
                    scope="tenant",
                    is_system=True,
                )
            )

    # 2. Restore users.attributes_json.
    op.add_column(
        "users",
        sa.Column("attributes_json", JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
    )

    # 3. Recreate legacy V1 tables.
    op.create_table(
        "domain_permissions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "domain_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("domains.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("subject_type", sa.String(16), nullable=False),
        sa.Column("subject_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("permission", sa.String(32), nullable=False, server_default="read"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("domain_id", "subject_type", "subject_id", name="domain_subject_unique"),
    )
    op.create_index("ix_domain_permissions_tenant_id", "domain_permissions", ["tenant_id"])
    op.create_index("ix_domain_permissions_domain_id", "domain_permissions", ["domain_id"])
    op.create_index("ix_domain_permissions_subject_type", "domain_permissions", ["subject_type"])
    op.create_index("ix_domain_permissions_subject_id", "domain_permissions", ["subject_id"])
    op.create_index(
        "ix_domain_permissions_tenant_subject",
        "domain_permissions",
        ["tenant_id", "subject_type", "subject_id"],
    )

    op.create_table(
        "rls_policies",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("subject_type", sa.String(16), nullable=False, server_default="role"),
        sa.Column("subject_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("predicate_json", JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_rls_policies_tenant_id", "rls_policies", ["tenant_id"])
    op.create_index("ix_rls_policies_dataset_id", "rls_policies", ["dataset_id"])
    op.create_index(
        "ix_rls_policies_tenant_dataset_active",
        "rls_policies",
        ["tenant_id", "dataset_id", "is_active"],
    )

    op.create_table(
        "cls_policies",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("column_name", sa.String(128), nullable=False),
        sa.Column("subject_type", sa.String(16), nullable=False, server_default="role"),
        sa.Column("subject_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("action", sa.String(32), nullable=False, server_default="mask_partial"),
        sa.Column("mask_config_json", JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_cls_policies_tenant_id", "cls_policies", ["tenant_id"])
    op.create_index("ix_cls_policies_dataset_id", "cls_policies", ["dataset_id"])
    op.create_index("ix_cls_policies_column_name", "cls_policies", ["column_name"])
    op.create_index(
        "ix_cls_policies_tenant_dataset_active",
        "cls_policies",
        ["tenant_id", "dataset_id", "is_active"],
    )
