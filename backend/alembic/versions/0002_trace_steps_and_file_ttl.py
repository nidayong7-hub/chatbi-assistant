"""Add query_trace_steps table, trace counters, and uploaded_files TTL fields.

Revision ID: 0002_trace_steps_and_file_ttl
Revises: 0001_initial_schema
Create Date: 2026-12-25 21:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_trace_steps_and_file_ttl"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> tuple[sa.Column[object], sa.Column[object]]:
    return (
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


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    json_type: sa.types.TypeEngine[object] = postgresql.JSONB() if is_pg else sa.JSON()

    with op.batch_alter_table("query_traces") as batch_op:
        batch_op.add_column(
            sa.Column("llm_call_count", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("is_recompute", sa.Boolean(), nullable=False, server_default=sa.false())
        )

    with op.batch_alter_table("uploaded_files") as batch_op:
        batch_op.add_column(sa.Column("schema_name", sa.String(length=128), nullable=True))
        batch_op.add_column(
            sa.Column("ttl_hours", sa.Integer(), nullable=False, server_default="24")
        )
        batch_op.add_column(sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_uploaded_files_expires_at", "uploaded_files", ["expires_at"])

    # Backfill expires_at for any pre-existing uploaded_files rows (default 24h TTL)
    if is_pg:
        op.execute(
            "UPDATE uploaded_files "
            "SET expires_at = created_at + (ttl_hours * INTERVAL '1 hour') "
            "WHERE expires_at IS NULL"
        )
    else:
        op.execute(
            "UPDATE uploaded_files "
            "SET expires_at = datetime(created_at, '+' || ttl_hours || ' hours') "
            "WHERE expires_at IS NULL"
        )

    op.create_table(
        "query_trace_steps",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "query_trace_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("query_traces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "parent_step_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("query_trace_steps.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("span_kind", sa.String(length=24), nullable=False, server_default="CHAIN"),
        sa.Column("step_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("stage", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="ok"),
        sa.Column("start_offset_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("model_name", sa.String(length=128), nullable=True),
        sa.Column("temperature", sa.Float(), nullable=True),
        sa.Column("max_tokens", sa.Integer(), nullable=True),
        sa.Column("ttft_ms", sa.Integer(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("dlp_masks_json", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("redaction_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("messages_json", json_type, nullable=True),
        sa.Column("input_payload_json", json_type, nullable=True),
        sa.Column("output_payload_json", json_type, nullable=True),
        sa.Column("output_format", sa.String(length=32), nullable=True),
        sa.Column("before_sql", sa.Text(), nullable=True),
        sa.Column("after_sql", sa.Text(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("attributes_json", json_type, nullable=False, server_default=sa.text("'{}'")),
        *_timestamps(),
    )
    op.create_index(
        "ix_query_trace_steps_query_trace_id",
        "query_trace_steps",
        ["query_trace_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_query_trace_steps_query_trace_id", table_name="query_trace_steps")
    op.drop_table("query_trace_steps")

    op.drop_index("ix_uploaded_files_expires_at", table_name="uploaded_files")
    with op.batch_alter_table("uploaded_files") as batch_op:
        batch_op.drop_column("expires_at")
        batch_op.drop_column("ttl_hours")
        batch_op.drop_column("schema_name")

    with op.batch_alter_table("query_traces") as batch_op:
        batch_op.drop_column("is_recompute")
        batch_op.drop_column("llm_call_count")
