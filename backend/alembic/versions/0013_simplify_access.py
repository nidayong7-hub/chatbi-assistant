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
BUILTIN_ROLE_NAMES = frozenset(name for name, _ in BUILTIN_TENANT_ROLES)


def _find_unique_names(conn: sa.Connection, table_name: str, cols: list[str]) -> list[str]:
    insp = sa.inspect(conn)
    names: list[str] = []
    for uq in insp.get_unique_constraints(table_name):
        if list(uq.get("column_names") or []) == cols and uq.get("name"):
            names.append(str(uq["name"]))
    return names


def _find_standalone_unique_indexes(
    conn: sa.Connection, table_name: str, cols: list[str]
) -> list[str]:
    """Return only standalone unique indexes (skip mirror indexes backing a UNIQUE constraint)."""
    insp = sa.inspect(conn)
    names: list[str] = []
    for idx in insp.get_indexes(table_name):
        if idx.get("duplicates_constraint"):
            continue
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


def _ensure_role_row(
    conn: sa.Connection,
    roles_tbl: sa.TableClause,
    *,
    tenant_id: uuid.UUID,
    name: str,
    description: str,
    scope: str,
    is_system: bool,
) -> uuid.UUID:
    row = conn.execute(
        sa.select(roles_tbl.c.id).where(
            roles_tbl.c.tenant_id == tenant_id,
            roles_tbl.c.name == name,
        )
    ).first()
    if row is not None:
        conn.execute(
            roles_tbl.update()
            .where(roles_tbl.c.id == row[0])
            .values(description=description, scope=scope, is_system=is_system)
        )
        return uuid.UUID(str(row[0]))
    new_id = uuid.uuid4()
    conn.execute(
        roles_tbl.insert().values(
            id=new_id,
            tenant_id=tenant_id,
            name=name,
            description=description,
            scope=scope,
            is_system=is_system,
        )
    )
    return new_id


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
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("user_id", sa.Uuid(as_uuid=True)),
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
    role_cols = {c["name"] for c in sa.inspect(conn).get_columns("roles")}
    if "tenant_id" not in role_cols:
        op.add_column("roles", sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=True))
    roles_tid_tbl = sa.table("roles", sa.column("tenant_id", sa.Uuid(as_uuid=True)))
    conn.execute(
        roles_tid_tbl.update()
        .where(roles_tid_tbl.c.tenant_id.is_(None))
        .values(tenant_id=DEFAULT_TENANT_ID)
    )

    # Drop UNIQUE constraint(s) first; PG16 automatically drops the backing index.
    uq_names = _find_unique_names(conn, "roles", ["name"])
    with op.batch_alter_table("roles") as batch_op:
        for name in uq_names:
            batch_op.drop_constraint(name, type_="unique")

    # Re-reflect AFTER constraint drop so we never drop a mirror index twice on PG16.
    standalone_uq_idxs = _find_standalone_unique_indexes(conn, "roles", ["name"])
    with op.batch_alter_table("roles") as batch_op:
        for idx_name in standalone_uq_idxs:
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
    _ensure_role_row(
        conn,
        roles_full,
        tenant_id=DEFAULT_TENANT_ID,
        name="super_admin",
        description="平台超级管理员（专职平台租户管理）",
        scope="platform",
        is_system=True,
    )

    tenants_tbl = sa.table("tenants", sa.column("id", sa.Uuid(as_uuid=True)))
    tenant_ids = [uuid.UUID(str(t)) for t in conn.execute(sa.select(tenants_tbl.c.id)).scalars()]
    for tid in tenant_ids:
        for role_name, role_desc in BUILTIN_TENANT_ROLES:
            _ensure_role_row(
                conn,
                roles_full,
                tenant_id=tid,
                name=role_name,
                description=role_desc,
                scope="tenant",
                is_system=True,
            )

    # 6. Repair cross-tenant user_roles for tenant-scoped roles (clone role per user.tenant_id).
    users_tbl = sa.table(
        "users",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("tenant_id", sa.Uuid(as_uuid=True)),
    )
    mismatched_links = conn.execute(
        sa.select(
            user_roles_tbl.c.id,
            user_roles_tbl.c.user_id,
            users_tbl.c.tenant_id.label("user_tid"),
            roles_full.c.name,
            roles_full.c.description,
            roles_full.c.scope,
            roles_full.c.is_system,
        )
        .join(users_tbl, users_tbl.c.id == user_roles_tbl.c.user_id)
        .join(roles_full, roles_full.c.id == user_roles_tbl.c.role_id)
        .where(
            roles_full.c.scope != "platform",
            users_tbl.c.tenant_id != roles_full.c.tenant_id,
        )
    ).all()
    for link_id, uid, user_tid, rname, rdesc, rscope, ris_sys in mismatched_links:
        target_role_id = _ensure_role_row(
            conn,
            roles_full,
            tenant_id=uuid.UUID(str(user_tid)),
            name=str(rname),
            description=str(rdesc or rname),
            scope=str(rscope or "tenant"),
            is_system=bool(ris_sys),
        )
        dup_link = conn.execute(
            sa.select(user_roles_tbl.c.id).where(
                user_roles_tbl.c.user_id == uid,
                user_roles_tbl.c.role_id == target_role_id,
            )
        ).first()
        if dup_link is not None:
            conn.execute(user_roles_tbl.delete().where(user_roles_tbl.c.id == link_id))
        else:
            conn.execute(
                user_roles_tbl.update()
                .where(user_roles_tbl.c.id == link_id)
                .values(role_id=target_role_id)
            )

    # 7. Normalize access_state.config to simplified single-source shape (no silent loosening).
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
        clean_role_defs = cfg.get("role_defs") if isinstance(cfg.get("role_defs"), dict) else {}
        clean_classified = (
            cfg.get("dataset_classified") if isinstance(cfg.get("dataset_classified"), dict) else {}
        )
        new_cfg = {
            "attributes": clean_attrs,
            "members": clean_members,
            "role_defs": clean_role_defs,
            "policies": [],
            "dataset_classified": clean_classified,
        }
        conn.execute(state_tbl.update().where(state_tbl.c.tenant_id == tid).values(config=new_cfg))


def downgrade() -> None:
    conn = op.get_bind()

    roles_full = sa.table(
        "roles",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("tenant_id", sa.Uuid(as_uuid=True)),
        sa.column("name", sa.String(64)),
        sa.column("description", sa.String(255)),
        sa.column("scope", sa.String(16)),
        sa.column("is_system", sa.Boolean()),
    )
    user_roles_tbl = sa.table(
        "user_roles",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("user_id", sa.Uuid(as_uuid=True)),
        sa.column("role_id", sa.Uuid(as_uuid=True)),
    )

    # 1. Refuse downgrade if custom (non-builtin) duplicate role names exist across tenants.
    dup_rows = (
        conn.execute(sa.text("SELECT name FROM roles GROUP BY name HAVING COUNT(*) > 1"))
        .scalars()
        .all()
    )
    for dup_name in dup_rows:
        if dup_name not in BUILTIN_ROLE_NAMES and dup_name != "super_admin":
            raise RuntimeError(
                f"Cannot downgrade 0013_simplify_access: duplicate role name '{dup_name}' "
                "across tenants."
            )

    # 2. Merge equivalent built-in role duplicates onto the canonical (default-tenant) row.
    for rname in (*BUILTIN_ROLE_NAMES, "super_admin"):
        candidates = conn.execute(
            sa.select(roles_full.c.id, roles_full.c.tenant_id).where(roles_full.c.name == rname)
        ).all()
        if len(candidates) <= 1:
            continue
        canonical = next(
            (cid for cid, ctid in candidates if uuid.UUID(str(ctid)) == DEFAULT_TENANT_ID),
            candidates[0][0],
        )
        dup_ids = [cid for cid, _ in candidates if cid != canonical]
        for dup_id in dup_ids:
            links = conn.execute(
                sa.select(user_roles_tbl.c.id, user_roles_tbl.c.user_id).where(
                    user_roles_tbl.c.role_id == dup_id
                )
            ).all()
            for link_id, uid in links:
                already = conn.execute(
                    sa.select(user_roles_tbl.c.id).where(
                        user_roles_tbl.c.user_id == uid,
                        user_roles_tbl.c.role_id == canonical,
                    )
                ).first()
                if already is not None:
                    conn.execute(user_roles_tbl.delete().where(user_roles_tbl.c.id == link_id))
                else:
                    conn.execute(
                        user_roles_tbl.update()
                        .where(user_roles_tbl.c.id == link_id)
                        .values(role_id=canonical)
                    )
            conn.execute(roles_full.delete().where(roles_full.c.id == dup_id))

    # 3. Restore roles global uq_roles_name constraint + non-unique ix_roles_name and drop tenant_id.
    role_indexes = {idx["name"] for idx in sa.inspect(conn).get_indexes("roles")}
    if "ix_roles_tenant_id" in role_indexes:
        op.drop_index("ix_roles_tenant_id", table_name="roles")
    with op.batch_alter_table("roles") as batch_op:
        batch_op.drop_constraint("uq_roles_tenant_name", type_="unique")
        batch_op.drop_constraint("fk_roles_tenant_id_tenants", type_="foreignkey")
        batch_op.drop_column("tenant_id")
        batch_op.create_unique_constraint("uq_roles_name", ["name"])
    role_indexes = {idx["name"] for idx in sa.inspect(conn).get_indexes("roles")}
    if "ix_roles_name" not in role_indexes:
        op.create_index("ix_roles_name", "roles", ["name"], unique=False)

    # Restore legacy data_steward and developer role rows.
    for rname, rdesc in (
        ("data_steward", "数据管家（语义口径治理与审核）"),
        ("developer", "平台研发（可检视本租户 Langfuse 全链路 Trace 与 DLP 审计）"),
    ):
        if (
            conn.execute(sa.select(roles_full.c.id).where(roles_full.c.name == rname)).first()
            is None
        ):
            conn.execute(
                roles_full.insert().values(
                    id=uuid.uuid4(),
                    name=rname,
                    description=rdesc,
                    scope="tenant",
                    is_system=True,
                )
            )

    # 4. Convert access_state.config back to 0012-compatible V2 schema (single-value attrs, no role_defs).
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
        restored_members: dict[str, dict[str, object]] = {}
        for uid, entry in raw_members.items():
            if not isinstance(entry, dict):
                continue
            raw_vals = entry.get("values") if isinstance(entry.get("values"), dict) else {}
            single_vals: dict[str, str] = {}
            for k, v in raw_vals.items():
                if isinstance(v, list):
                    first = next((str(x).strip() for x in v if str(x).strip()), "")
                    if first:
                        single_vals[str(k)] = first
                elif v is not None and str(v).strip():
                    single_vals[str(k)] = str(v).strip()
            restored_members[str(uid)] = {"orgs": [], "values": single_vals}
        restored_cfg = {
            "organizations": {},
            "attributes": clean_attrs,
            "members": restored_members,
            "operations": {},
            "policies": [],
            "drafts": [],
        }
        conn.execute(
            state_tbl.update().where(state_tbl.c.tenant_id == tid).values(config=restored_cfg)
        )

    # 5. Restore users.attributes_json.
    op.add_column(
        "users",
        sa.Column("attributes_json", JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
    )

    # 6. Recreate legacy V1 tables.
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
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "domain_id", "subject_type", "subject_id", name="domain_subject_unique"
        ),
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
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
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
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_cls_policies_tenant_id", "cls_policies", ["tenant_id"])
    op.create_index("ix_cls_policies_dataset_id", "cls_policies", ["dataset_id"])
    op.create_index("ix_cls_policies_column_name", "cls_policies", ["column_name"])
    op.create_index(
        "ix_cls_policies_tenant_dataset_active",
        "cls_policies",
        ["tenant_id", "dataset_id", "is_active"],
    )
