"""Add semantic governance fields (status, version, no_egress, YAML keys) and pg_trgm indexes.

Revision ID: 0003_semantic_trgm
Revises: 0002_trace_steps_and_file_ttl
Create Date: 2026-12-26 12:15:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_semantic_trgm"
down_revision: str | None = "0002_trace_steps_and_file_ttl"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Only track indexes created by 0003; do NOT touch the 3 trgm indexes owned by 0001
# (ix_metrics_name_trgm, ix_dimensions_name_trgm, ix_golden_sqls_question_trgm).
_PG_TRGM_INDEXES: tuple[tuple[str, str, str], ...] = (
    ("ix_datasets_name_trgm", "datasets", "name"),
    ("ix_business_rules_title_trgm", "business_rules", "title"),
)


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    json_type: sa.types.TypeEngine[object] = postgresql.JSONB() if is_pg else sa.JSON()

    with op.batch_alter_table("domains") as batch_op:
        batch_op.add_column(
            sa.Column("no_egress", sa.Boolean(), nullable=False, server_default=sa.false())
        )

    with op.batch_alter_table("datasets") as batch_op:
        batch_op.add_column(
            sa.Column("no_egress", sa.Boolean(), nullable=False, server_default=sa.false())
        )

    with op.batch_alter_table("metrics") as batch_op:
        batch_op.add_column(
            sa.Column("status", sa.String(length=24), nullable=False, server_default="draft")
        )
        batch_op.add_column(
            sa.Column("version", sa.String(length=32), nullable=False, server_default="v1.0")
        )
        batch_op.add_column(
            sa.Column("no_egress", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(
            sa.Column("metadata_json", json_type, nullable=False, server_default=sa.text("'{}'"))
        )
    op.create_index("ix_metrics_status", "metrics", ["status"])

    with op.batch_alter_table("dimensions") as batch_op:
        batch_op.add_column(
            sa.Column("no_egress", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(
            sa.Column("metadata_json", json_type, nullable=False, server_default=sa.text("'{}'"))
        )

    with op.batch_alter_table("business_rules") as batch_op:
        batch_op.add_column(sa.Column("code", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("sql_expr", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("triggers_json", json_type, nullable=False, server_default=sa.text("'[]'"))
        )
        batch_op.add_column(
            sa.Column("metadata_json", json_type, nullable=False, server_default=sa.text("'{}'"))
        )
        batch_op.create_unique_constraint("domain_rule_code_unique", ["domain_id", "code"])
    op.create_index("ix_business_rules_code", "business_rules", ["code"])

    with op.batch_alter_table("golden_sqls") as batch_op:
        batch_op.add_column(sa.Column("code", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column("variants_json", json_type, nullable=False, server_default=sa.text("'[]'"))
        )
        batch_op.add_column(
            sa.Column(
                "metric_codes_json", json_type, nullable=False, server_default=sa.text("'[]'")
            )
        )
        batch_op.add_column(
            sa.Column("source", sa.String(length=32), nullable=False, server_default="manual")
        )
        batch_op.add_column(
            sa.Column("status", sa.String(length=24), nullable=False, server_default="verified")
        )
        batch_op.add_column(
            sa.Column("hit_count", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.create_unique_constraint("dataset_golden_sql_code_unique", ["dataset_id", "code"])
    op.create_index("ix_golden_sqls_code", "golden_sqls", ["code"])
    op.create_index("ix_golden_sqls_status", "golden_sqls", ["status"])

    # Backfill golden_sqls.status from legacy is_verified flag
    if is_pg:
        op.execute(
            "UPDATE golden_sqls SET status = CASE WHEN is_verified IS TRUE "
            "THEN 'verified' ELSE 'draft' END"
        )
    else:
        op.execute(
            "UPDATE golden_sqls SET status = CASE WHEN is_verified = 1 "
            "THEN 'verified' ELSE 'draft' END"
        )

    if is_pg:
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        for idx_name, table_name, column_name in _PG_TRGM_INDEXES:
            op.execute(
                f"CREATE INDEX IF NOT EXISTS {idx_name} "
                f"ON {table_name} USING gin ({column_name} gin_trgm_ops)"
            )


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        for idx_name, _table_name, _column_name in _PG_TRGM_INDEXES:
            op.execute(f"DROP INDEX IF EXISTS {idx_name}")

    op.drop_index("ix_golden_sqls_status", table_name="golden_sqls")
    op.drop_index("ix_golden_sqls_code", table_name="golden_sqls")
    with op.batch_alter_table("golden_sqls") as batch_op:
        batch_op.drop_constraint("dataset_golden_sql_code_unique", type_="unique")
        batch_op.drop_column("hit_count")
        batch_op.drop_column("status")
        batch_op.drop_column("source")
        batch_op.drop_column("metric_codes_json")
        batch_op.drop_column("variants_json")
        batch_op.drop_column("code")

    op.drop_index("ix_business_rules_code", table_name="business_rules")
    with op.batch_alter_table("business_rules") as batch_op:
        batch_op.drop_constraint("domain_rule_code_unique", type_="unique")
        batch_op.drop_column("metadata_json")
        batch_op.drop_column("triggers_json")
        batch_op.drop_column("sql_expr")
        batch_op.drop_column("code")

    with op.batch_alter_table("dimensions") as batch_op:
        batch_op.drop_column("metadata_json")
        batch_op.drop_column("no_egress")

    op.drop_index("ix_metrics_status", table_name="metrics")
    with op.batch_alter_table("metrics") as batch_op:
        batch_op.drop_column("metadata_json")
        batch_op.drop_column("no_egress")
        batch_op.drop_column("version")
        batch_op.drop_column("status")

    with op.batch_alter_table("datasets") as batch_op:
        batch_op.drop_column("no_egress")

    with op.batch_alter_table("domains") as batch_op:
        batch_op.drop_column("no_egress")
