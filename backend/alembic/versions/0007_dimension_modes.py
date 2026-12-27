"""Separate time, finite and locally indexed dimension values."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007_dimension_modes"
down_revision = "0006_python_metrics"
branch_labels = None
depends_on = None

json_type = sa.JSON().with_variant(JSONB(), "postgresql")
columns = [
    sa.Column("value_mode", sa.String(16), nullable=False, server_default="enum"),
    sa.Column("default_time_granularity", sa.String(12)),
    sa.Column("allowed_granularities_json", json_type, nullable=False, server_default="[]"),
    sa.Column("multi_match_policy", sa.String(12), nullable=False, server_default="contains"),
    sa.Column("ambiguity_policy", sa.String(20), nullable=False, server_default="force_clarify"),
    sa.Column("disambiguation_priority", sa.Integer, nullable=False, server_default="0"),
    sa.Column("sync_source_table", sa.String(384)),
    sa.Column("sync_source_column", sa.String(128)),
    sa.Column("sync_max_values", sa.Integer, nullable=False, server_default="20000"),
    sa.Column("synced_value_count", sa.Integer, nullable=False, server_default="0"),
    sa.Column("last_synced_at", sa.DateTime(timezone=True)),
    sa.Column("sync_status", sa.String(24), nullable=False, server_default="idle"),
    sa.Column("sync_error", sa.Text),
]


def upgrade() -> None:
    for col in columns:
        op.add_column("dimensions", col)
    dimensions = sa.table(
        "dimensions",
        sa.column("id", sa.Uuid()),
        sa.column("metadata_json", json_type),
        sa.column("is_time_dimension"),
        sa.column("enum_values_json", json_type),
        sa.column("value_mode"),
    )
    conn = op.get_bind()
    for row in conn.execute(sa.select(dimensions)).mappings().all():
        meta = row["metadata_json"] or {}
        values = row["enum_values_json"] or []
        if row["is_time_dimension"] or meta.get("dim_type") == "time":
            mode = "time"
        elif (
            meta.get("high_cardinality")
            or meta.get("is_high_cardinality")
            or len(values) > 50
            or (not values and meta.get("pg_trgm_local"))
        ):
            mode = "open_entity"
        else:
            continue
        conn.execute(
            dimensions.update()
            .where(dimensions.c.id == row["id"])
            .values(value_mode=mode, is_time_dimension=mode == "time")
        )
    op.create_table(
        "dimension_value_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "dimension_id",
            sa.Uuid(),
            sa.ForeignKey("dimensions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("canonical_value", sa.Text(), nullable=False),
        sa.Column("normalized_value", sa.Text(), nullable=False),
        sa.Column("aliases_json", json_type, nullable=False, server_default="[]"),
        sa.Column("hit_weight", sa.Integer(), nullable=False, server_default="0"),
        *(
            sa.Column(
                name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
            )
            for name in ("synced_at", "created_at", "updated_at")
        ),
        sa.UniqueConstraint("dimension_id", "canonical_value", name="uq_dimension_canonical"),
    )
    if conn.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        op.create_index(
            "ix_dimension_values_trgm",
            "dimension_value_entries",
            ["normalized_value"],
            postgresql_using="gin",
            postgresql_ops={"normalized_value": "gin_trgm_ops"},
        )


def downgrade() -> None:
    op.drop_table("dimension_value_entries")
    for col in reversed(columns):
        op.drop_column("dimensions", col.name)
