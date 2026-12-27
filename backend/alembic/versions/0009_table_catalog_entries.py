"""Add unified table_catalog_entries table and nullable semantic_embeddings.domain_id.

Supports two-stage retrieval over both modeled datasets and unmodeled physical tables without
auto-creating semantic layer metrics/dimensions/rules/golden_sqls. Strictly reversible.

Revision ID: 0009_table_catalog_entries
Revises: 0008_semantic_embeddings
Create Date: 2026-12-28 02:10:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_table_catalog_entries"
down_revision: str | None = "0008_semantic_embeddings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "table_catalog_entries",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "datasource_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "domain_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("domains.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("schema_name", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("table_name", sa.String(length=255), nullable=False),
        sa.Column("table_type", sa.String(length=32), nullable=False, server_default="table"),
        sa.Column("display_name", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("table_comment", sa.Text(), nullable=False, server_default=""),
        sa.Column("column_comments_json", sa.JSON(), nullable=False),
        sa.Column("business_description", sa.Text(), nullable=False, server_default=""),
        sa.Column("aliases_json", sa.JSON(), nullable=False),
        sa.Column("sample_questions_json", sa.JSON(), nullable=False),
        sa.Column("is_modeled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("no_egress", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sync_hash", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.UniqueConstraint(
            "datasource_id",
            "schema_name",
            "table_name",
            name="uq_table_catalog_ds_schema_table",
        ),
    )
    op.create_index(
        "ix_table_catalog_entries_datasource_id",
        "table_catalog_entries",
        ["datasource_id"],
    )
    op.create_index(
        "ix_table_catalog_entries_domain_id",
        "table_catalog_entries",
        ["domain_id"],
    )
    op.create_index(
        "ix_table_catalog_entries_dataset_id",
        "table_catalog_entries",
        ["dataset_id"],
    )
    op.create_index(
        "ix_table_catalog_datasource_active",
        "table_catalog_entries",
        ["datasource_id", "is_active"],
    )
    op.create_index(
        "ix_table_catalog_domain_active",
        "table_catalog_entries",
        ["domain_id", "is_active"],
    )
    op.create_index(
        "ix_table_catalog_modeled_active",
        "table_catalog_entries",
        ["is_modeled", "is_active"],
    )

    with op.batch_alter_table("semantic_embeddings") as batch_op:
        batch_op.alter_column(
            "domain_id",
            existing_type=sa.Uuid(as_uuid=True),
            nullable=True,
        )


def downgrade() -> None:
    # Unmodeled table_catalog embeddings may have domain_id=NULL; remove them before restoring
    # the NOT NULL constraint from 0008_semantic_embeddings.
    op.execute(sa.text("DELETE FROM semantic_embeddings WHERE domain_id IS NULL"))
    with op.batch_alter_table("semantic_embeddings") as batch_op:
        batch_op.alter_column(
            "domain_id",
            existing_type=sa.Uuid(as_uuid=True),
            nullable=False,
        )

    op.drop_index("ix_table_catalog_modeled_active", table_name="table_catalog_entries")
    op.drop_index("ix_table_catalog_domain_active", table_name="table_catalog_entries")
    op.drop_index("ix_table_catalog_datasource_active", table_name="table_catalog_entries")
    op.drop_index("ix_table_catalog_entries_dataset_id", table_name="table_catalog_entries")
    op.drop_index("ix_table_catalog_entries_domain_id", table_name="table_catalog_entries")
    op.drop_index("ix_table_catalog_entries_datasource_id", table_name="table_catalog_entries")
    op.drop_table("table_catalog_entries")
