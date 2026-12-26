"""Track 1 Python metrics, immutable review history and last successful trial."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006_python_metrics"
down_revision = "0005_unmodeled_query"
branch_labels = None
depends_on = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(JSONB(), "postgresql")
    op.add_column(
        "metrics", sa.Column("compute_mode", sa.String(12), nullable=False, server_default="sql")
    )
    op.add_column("metrics", sa.Column("python_config", json_type, nullable=True))
    op.add_column(
        "metrics", sa.Column("history_json", json_type, nullable=False, server_default="[]")
    )
    op.create_table(
        "metric_trials",
        sa.Column(
            "dataset_id",
            sa.Uuid(),
            sa.ForeignKey("datasets.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("code", sa.String(64), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("metric_trials")
    for column in ("history_json", "python_config", "compute_mode"):
        op.drop_column("metrics", column)
