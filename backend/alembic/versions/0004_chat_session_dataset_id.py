"""Add dataset_id column to chat_sessions.

Revision ID: 0004_chat_session_dataset_id
Revises: 0003_semantic_trgm
Create Date: 2026-12-26 22:05:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_chat_session_dataset_id"
down_revision: str | None = "0003_semantic_trgm"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("chat_sessions") as batch_op:
        batch_op.add_column(sa.Column("dataset_id", sa.Uuid(), nullable=True))
        batch_op.create_index("ix_chat_sessions_dataset_id", ["dataset_id"])
        batch_op.create_foreign_key(
            "fk_chat_sessions_dataset_id",
            "datasets",
            ["dataset_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("chat_sessions") as batch_op:
        batch_op.drop_constraint("fk_chat_sessions_dataset_id", type_="foreignkey")
        batch_op.drop_index("ix_chat_sessions_dataset_id")
        batch_op.drop_column("dataset_id")
