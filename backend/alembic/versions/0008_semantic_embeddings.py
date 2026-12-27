"""Add isolated semantic_embeddings and semantic_embedding_profiles tables.

Leaves legacy vector(1536) columns on datasets/metrics/golden_sqls untouched for compatibility
and isolates vectors strictly by (model_name, model_version, dimension).

Revision ID: 0008_semantic_embeddings
Revises: 0007_dimension_modes
Create Date: 2026-12-28 01:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "0008_semantic_embeddings"
down_revision: str | None = "0007_dimension_modes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    vector_type: sa.types.TypeEngine[object] = Vector() if is_pg else sa.JSON()

    if is_pg:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "semantic_embedding_profiles",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("provider", sa.String(length=48), nullable=False),
        sa.Column("model_name", sa.String(length=160), nullable=False),
        sa.Column("model_version", sa.String(length=64), nullable=False, server_default="v1"),
        sa.Column("dimension", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="empty"),
        sa.Column("total_assets", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("indexed_assets", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_no_egress", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_assets", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_indexed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_error_message", sa.Text(), nullable=True),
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
            "model_name",
            "model_version",
            "dimension",
            name="uq_semantic_emb_profile",
        ),
    )
    op.create_index(
        "ix_semantic_embedding_profiles_status",
        "semantic_embedding_profiles",
        ["status"],
    )

    op.create_table(
        "semantic_embeddings",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "domain_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("domains.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("provider", sa.String(length=48), nullable=False),
        sa.Column("model_name", sa.String(length=160), nullable=False),
        sa.Column("model_version", sa.String(length=64), nullable=False, server_default="v1"),
        sa.Column("dimension", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="ready"),
        sa.Column("no_egress", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_sensitive", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("embedding", vector_type, nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=True),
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
            "entity_type",
            "entity_id",
            "model_name",
            "model_version",
            "dimension",
            name="uq_semantic_emb_entity_profile",
        ),
    )
    op.create_index("ix_semantic_embeddings_entity_type", "semantic_embeddings", ["entity_type"])
    op.create_index("ix_semantic_embeddings_entity_id", "semantic_embeddings", ["entity_id"])
    op.create_index("ix_semantic_embeddings_domain_id", "semantic_embeddings", ["domain_id"])
    op.create_index("ix_semantic_embeddings_dataset_id", "semantic_embeddings", ["dataset_id"])
    op.create_index("ix_semantic_embeddings_status", "semantic_embeddings", ["status"])
    op.create_index(
        "ix_semantic_emb_profile_status",
        "semantic_embeddings",
        ["model_name", "model_version", "dimension", "status", "entity_type"],
    )


def downgrade() -> None:
    op.drop_index("ix_semantic_emb_profile_status", table_name="semantic_embeddings")
    op.drop_index("ix_semantic_embeddings_status", table_name="semantic_embeddings")
    op.drop_index("ix_semantic_embeddings_dataset_id", table_name="semantic_embeddings")
    op.drop_index("ix_semantic_embeddings_domain_id", table_name="semantic_embeddings")
    op.drop_index("ix_semantic_embeddings_entity_id", table_name="semantic_embeddings")
    op.drop_index("ix_semantic_embeddings_entity_type", table_name="semantic_embeddings")
    op.drop_table("semantic_embeddings")

    op.drop_index(
        "ix_semantic_embedding_profiles_status",
        table_name="semantic_embedding_profiles",
    )
    op.drop_table("semantic_embedding_profiles")
