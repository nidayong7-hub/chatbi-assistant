"""Additive, empty V2 policy store. No customer tables are rewritten."""

import sqlalchemy as sa
from alembic import op
from app.db.base import JSONType

revision = "0011_access_v2"
down_revision = "0010_domain_dashboards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("query_traces", sa.Column("access_stamp", sa.String(64), nullable=True))
    state = op.create_table(
        "access_state",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("config", JSONType, nullable=False, server_default="{}"),
    )
    op.bulk_insert(state, [{"id": 1, "revision": 0}])
    op.create_table(
        "access_changes",
        sa.Column("revision", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("target", sa.String(255), nullable=False),
        *(
            sa.Column(key, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
            for key in ("created_at", "updated_at")
        ),
    )


def downgrade() -> None:
    op.drop_column("query_traces", "access_stamp")
    op.drop_table("access_changes")
    op.drop_table("access_state")
