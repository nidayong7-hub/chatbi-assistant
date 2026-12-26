"""Allow source-level control of unmodeled queries and retain the execution caliber."""

import sqlalchemy as sa
from alembic import op

revision = "0005_unmodeled_query"
down_revision = "0004_chat_session_dataset_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "datasources",
        sa.Column("allow_unmodeled_query", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column("query_traces", sa.Column("caliber_badge", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("query_traces", "caliber_badge")
    op.drop_column("datasources", "allow_unmodeled_query")
