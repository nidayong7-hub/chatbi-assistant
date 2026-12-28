"""Shared dashboard definitions and locked chat sessions."""

import sqlalchemy as sa
from alembic import op
from app.db.base import JSONType

revision = "0010_domain_dashboards"
down_revision = "0009_table_catalog_entries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "domain_dashboards",
        sa.Column("domain_id", sa.Uuid(), nullable=False),
        sa.Column("mode", sa.String(length=12), server_default="auto", nullable=False),
        sa.Column("revision", sa.BigInteger(), server_default="1", nullable=False),
        sa.Column(
            "default_range_json",
            JSONType,
            server_default='{"kind":"relative","days":30}',
            nullable=False,
        ),
        sa.Column("bindings_json", JSONType, server_default="{}", nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "revision > 0 AND mode IN ('auto','custom')",
            name=op.f("ck_domain_dashboards_valid_revision"),
        ),
        sa.ForeignKeyConstraint(
            ["domain_id"],
            ["domains.id"],
            name=op.f("fk_domain_dashboards_domain_id_domains"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_domain_dashboards_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_domain_dashboards")),
        sa.UniqueConstraint("domain_id", name=op.f("uq_domain_dashboards_domain_id")),
    )
    op.create_table(
        "domain_dashboard_cards",
        sa.Column("dashboard_id", sa.Uuid(), nullable=False),
        sa.Column("dataset_id", sa.Uuid(), nullable=False),
        sa.Column("metric_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=80), nullable=True),
        sa.Column("chart_type", sa.String(length=8), nullable=False),
        sa.Column("width", sa.String(length=4), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("options_json", JSONType, server_default="{}", nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(kind='metric' AND metric_id IS NOT NULL) OR (kind='record_count' AND metric_id IS NULL)",
            name=op.f("ck_domain_dashboard_cards_valid_metric"),
        ),
        sa.CheckConstraint(
            "position BETWEEN 0 AND 15 AND width IN ('half','full') AND chart_type IN ('kpi','line','bar','pie','table')",
            name=op.f("ck_domain_dashboard_cards_valid_layout"),
        ),
        sa.ForeignKeyConstraint(
            ["dashboard_id"],
            ["domain_dashboards.id"],
            name=op.f("fk_domain_dashboard_cards_dashboard_id_domain_dashboards"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets.id"],
            name=op.f("fk_domain_dashboard_cards_dataset_id_datasets"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["metric_id"],
            ["metrics.id"],
            name=op.f("fk_domain_dashboard_cards_metric_id_metrics"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_domain_dashboard_cards")),
        sa.UniqueConstraint(
            "dashboard_id", "position", name=op.f("uq_domain_dashboard_cards_dashboard_id")
        ),
    )
    op.create_index(
        op.f("ix_domain_dashboard_cards_dataset_id"),
        "domain_dashboard_cards",
        ["dataset_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_domain_dashboard_cards_metric_id"),
        "domain_dashboard_cards",
        ["metric_id"],
        unique=False,
    )
    op.add_column(
        "chat_sessions",
        sa.Column("dashboard_locked", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("chat_sessions", "dashboard_locked")
    op.drop_table("domain_dashboard_cards")
    op.drop_table("domain_dashboards")
