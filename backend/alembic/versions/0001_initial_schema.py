"""Initial PostgreSQL 16 schema with pgvector and pg_trgm extensions.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-25 00:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: str | None = None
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
    vector_type: sa.types.TypeEngine[object] = Vector(1536) if is_pg else sa.JSON()

    if is_pg:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    # --- Auth & RBAC ---
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("username", sa.String(length=100), nullable=False),
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("attributes_json", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.UniqueConstraint("username", name="uq_users_username"),
    )
    op.create_index("ix_users_email", "users", ["email"])
    op.create_index("ix_users_username", "users", ["username"])

    op.create_table(
        "roles",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.false()),
        *_timestamps(),
        sa.UniqueConstraint("name", name="uq_roles_name"),
    )
    op.create_index("ix_roles_name", "roles", ["name"])

    op.create_table(
        "user_roles",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "role_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("roles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        *_timestamps(),
        sa.UniqueConstraint("user_id", "role_id", name="user_role_unique"),
    )
    op.create_index("ix_user_roles_user_id", "user_roles", ["user_id"])
    op.create_index("ix_user_roles_role_id", "user_roles", ["role_id"])

    op.create_table(
        "refresh_tokens",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replaced_by_hash", sa.String(length=64), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("token_hash", name="uq_refresh_tokens_token_hash"),
    )
    op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"])
    op.create_index("ix_refresh_tokens_token_hash", "refresh_tokens", ["token_hash"])
    op.create_index("ix_refresh_tokens_expires_at", "refresh_tokens", ["expires_at"])

    # --- DataSources & Uploaded Files ---
    op.create_table(
        "datasources",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("engine_type", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "connection_meta_json", json_type, nullable=False, server_default=sa.text("'{}'")
        ),
        sa.Column("credentials_encrypted", sa.Text(), nullable=False),
        sa.Column(
            "encryption_key_version", sa.String(length=16), nullable=False, server_default="v1"
        ),
        sa.Column("is_read_only", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("default_timeout_seconds", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("max_rows", sa.Integer(), nullable=False, server_default="10000"),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_status", sa.String(length=32), nullable=True),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        *_timestamps(),
        sa.UniqueConstraint("name", name="uq_datasources_name"),
    )
    op.create_index("ix_datasources_name", "datasources", ["name"])
    op.create_index("ix_datasources_engine_type", "datasources", ["engine_type"])

    op.create_table(
        "uploaded_files",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "datasource_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasources.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("file_ext", sa.String(length=16), nullable=False),
        sa.Column("storage_path", sa.Text(), nullable=False),
        sa.Column("duckdb_path", sa.Text(), nullable=True),
        sa.Column("duckdb_table_name", sa.String(length=128), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("row_count", sa.BigInteger(), nullable=True),
        sa.Column("schema_json", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("error_message", sa.Text(), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_uploaded_files_owner_id", "uploaded_files", ["owner_id"])
    op.create_index("ix_uploaded_files_sha256", "uploaded_files", ["sha256"])
    op.create_index("ix_uploaded_files_status", "uploaded_files", ["status"])

    # --- Semantic Layer ---
    op.create_table(
        "domains",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("egress_dlp_level", sa.String(length=8), nullable=False, server_default="L1"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        *_timestamps(),
        sa.UniqueConstraint("code", name="uq_domains_code"),
    )
    op.create_index("ix_domains_code", "domains", ["code"])

    op.create_table(
        "datasets",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "domain_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("domains.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "datasource_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasources.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_schema", sa.String(length=128), nullable=True),
        sa.Column("source_table", sa.String(length=255), nullable=False),
        sa.Column("base_sql", sa.Text(), nullable=True),
        sa.Column("default_time_column", sa.String(length=128), nullable=True),
        sa.Column("allow_track2_sql", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("egress_dlp_level", sa.String(length=8), nullable=False, server_default="L1"),
        sa.Column("columns_json", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("embedding", vector_type, nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
        sa.UniqueConstraint("domain_id", "code", name="domain_dataset_code_unique"),
    )
    op.create_index("ix_datasets_domain_id", "datasets", ["domain_id"])
    op.create_index("ix_datasets_datasource_id", "datasets", ["datasource_id"])
    op.create_index("ix_datasets_code", "datasets", ["code"])

    op.create_table(
        "metrics",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("expression_sql", sa.Text(), nullable=False),
        sa.Column("agg_type", sa.String(length=32), nullable=False, server_default="custom"),
        sa.Column("unit", sa.String(length=32), nullable=True),
        sa.Column("synonyms_json", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("embedding", vector_type, nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
        sa.UniqueConstraint("dataset_id", "code", name="dataset_metric_code_unique"),
    )
    op.create_index("ix_metrics_dataset_id", "metrics", ["dataset_id"])
    op.create_index("ix_metrics_code", "metrics", ["code"])

    op.create_table(
        "dimensions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("column_expr", sa.Text(), nullable=False),
        sa.Column("data_type", sa.String(length=32), nullable=False, server_default="string"),
        sa.Column("is_time_dimension", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_sensitive", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("enum_values_json", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("synonyms_json", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
        sa.UniqueConstraint("dataset_id", "code", name="dataset_dimension_code_unique"),
    )
    op.create_index("ix_dimensions_dataset_id", "dimensions", ["dataset_id"])
    op.create_index("ix_dimensions_code", "dimensions", ["code"])

    op.create_table(
        "business_rules",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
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
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("rule_text", sa.Text(), nullable=False),
        sa.Column("rule_type", sa.String(length=32), nullable=False, server_default="terminology"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
    )
    op.create_index("ix_business_rules_domain_id", "business_rules", ["domain_id"])
    op.create_index("ix_business_rules_dataset_id", "business_rules", ["dataset_id"])

    op.create_table(
        "golden_sqls",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("dialect", sa.String(length=32), nullable=False, server_default="postgres"),
        sa.Column("sql_text", sa.Text(), nullable=False),
        sa.Column("spec_json", json_type, nullable=True),
        sa.Column("tags_json", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("embedding", vector_type, nullable=True),
        sa.Column("is_verified", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        *_timestamps(),
    )
    op.create_index("ix_golden_sqls_dataset_id", "golden_sqls", ["dataset_id"])

    # --- Governance (Domain Permissions / RLS / CLS) ---
    op.create_table(
        "domain_permissions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "domain_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("domains.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("subject_type", sa.String(length=16), nullable=False),
        sa.Column("subject_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("permission", sa.String(length=32), nullable=False, server_default="read"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
        sa.UniqueConstraint(
            "domain_id", "subject_type", "subject_id", name="domain_subject_unique"
        ),
    )
    op.create_index("ix_domain_permissions_domain_id", "domain_permissions", ["domain_id"])
    op.create_index("ix_domain_permissions_subject_type", "domain_permissions", ["subject_type"])
    op.create_index("ix_domain_permissions_subject_id", "domain_permissions", ["subject_id"])

    op.create_table(
        "rls_policies",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("subject_type", sa.String(length=16), nullable=False, server_default="role"),
        sa.Column("subject_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("predicate_json", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
    )
    op.create_index("ix_rls_policies_dataset_id", "rls_policies", ["dataset_id"])

    op.create_table(
        "cls_policies",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("column_name", sa.String(length=128), nullable=False),
        sa.Column("subject_type", sa.String(length=16), nullable=False, server_default="role"),
        sa.Column("subject_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("action", sa.String(length=32), nullable=False, server_default="mask_partial"),
        sa.Column("mask_config_json", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
    )
    op.create_index("ix_cls_policies_dataset_id", "cls_policies", ["dataset_id"])
    op.create_index("ix_cls_policies_column_name", "cls_policies", ["column_name"])

    # --- Chat & Audit ---
    op.create_table(
        "chat_sessions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "domain_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("domains.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "uploaded_file_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("uploaded_files.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("title", sa.String(length=200), nullable=False, server_default="新对话"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        *_timestamps(),
    )
    op.create_index("ix_chat_sessions_user_id", "chat_sessions", ["user_id"])
    op.create_index("ix_chat_sessions_domain_id", "chat_sessions", ["domain_id"])

    op.create_table(
        "query_traces",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "session_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("chat_sessions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "datasource_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasources.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("track", sa.String(length=32), nullable=False, server_default="track1_spec"),
        sa.Column("spec_json", json_type, nullable=True),
        sa.Column("generated_sql", sa.Text(), nullable=True),
        sa.Column("guarded_sql", sa.Text(), nullable=True),
        sa.Column("dialect", sa.String(length=32), nullable=True),
        sa.Column("guard_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("guard_notes_json", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column(
            "execution_status", sa.String(length=32), nullable=False, server_default="pending"
        ),
        sa.Column("row_count", sa.BigInteger(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_query_traces_request_id", "query_traces", ["request_id"])
    op.create_index("ix_query_traces_user_id", "query_traces", ["user_id"])
    op.create_index("ix_query_traces_session_id", "query_traces", ["session_id"])
    op.create_index("ix_query_traces_dataset_id", "query_traces", ["dataset_id"])
    op.create_index("ix_query_traces_execution_status", "query_traces", ["execution_status"])

    op.create_table(
        "chat_messages",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "session_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("metadata_json", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "query_trace_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("query_traces.id", ondelete="SET NULL"),
            nullable=True,
        ),
        *_timestamps(),
    )
    op.create_index("ix_chat_messages_session_id", "chat_messages", ["session_id"])

    op.create_table(
        "llm_egress_audits",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "query_trace_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("query_traces.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("dlp_level", sa.String(length=8), nullable=False, server_default="L1"),
        sa.Column("allowed", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("matched_rules_json", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("redaction_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("block_reason", sa.Text(), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_llm_egress_audits_request_id", "llm_egress_audits", ["request_id"])
    op.create_index("ix_llm_egress_audits_user_id", "llm_egress_audits", ["user_id"])
    op.create_index("ix_llm_egress_audits_query_trace_id", "llm_egress_audits", ["query_trace_id"])
    op.create_index("ix_llm_egress_audits_allowed", "llm_egress_audits", ["allowed"])

    # --- Feedback & Evaluation ---
    op.create_table(
        "user_feedbacks",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "chat_message_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("chat_messages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "query_trace_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("query_traces.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("corrected_sql", sa.Text(), nullable=True),
        sa.Column("promoted_to_golden", sa.Boolean(), nullable=False, server_default=sa.false()),
        *_timestamps(),
    )
    op.create_index("ix_user_feedbacks_user_id", "user_feedbacks", ["user_id"])
    op.create_index("ix_user_feedbacks_chat_message_id", "user_feedbacks", ["chat_message_id"])

    op.create_table(
        "eval_datasets",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "domain_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("domains.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("version", sa.String(length=32), nullable=False, server_default="v1"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
        sa.UniqueConstraint("name", name="uq_eval_datasets_name"),
    )
    op.create_index("ix_eval_datasets_domain_id", "eval_datasets", ["domain_id"])

    op.create_table(
        "eval_cases",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "eval_dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("eval_datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("expected_sql", sa.Text(), nullable=True),
        sa.Column("expected_spec_json", json_type, nullable=True),
        sa.Column("expected_result_json", json_type, nullable=True),
        sa.Column("expect_blocked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("tags_json", json_type, nullable=False, server_default=sa.text("'[]'")),
        *_timestamps(),
    )
    op.create_index("ix_eval_cases_eval_dataset_id", "eval_cases", ["eval_dataset_id"])

    op.create_table(
        "eval_runs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "eval_dataset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("eval_datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("total_cases", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("passed_cases", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("accuracy", sa.Float(), nullable=True),
        sa.Column("summary_json", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "triggered_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        *_timestamps(),
    )
    op.create_index("ix_eval_runs_eval_dataset_id", "eval_runs", ["eval_dataset_id"])
    op.create_index("ix_eval_runs_status", "eval_runs", ["status"])

    op.create_table(
        "eval_run_items",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "eval_run_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("eval_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "eval_case_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("eval_cases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "query_trace_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("query_traces.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("passed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("generated_sql", sa.Text(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_eval_run_items_eval_run_id", "eval_run_items", ["eval_run_id"])
    op.create_index("ix_eval_run_items_eval_case_id", "eval_run_items", ["eval_case_id"])

    if is_pg:
        # Trigram indexes for fuzzy matching on semantic names and golden questions
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_metrics_name_trgm ON metrics USING gin (name gin_trgm_ops)"
        )
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_dimensions_name_trgm "
            "ON dimensions USING gin (name gin_trgm_ops)"
        )
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_golden_sqls_question_trgm "
            "ON golden_sqls USING gin (question gin_trgm_ops)"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP INDEX IF EXISTS ix_golden_sqls_question_trgm")
        op.execute("DROP INDEX IF EXISTS ix_dimensions_name_trgm")
        op.execute("DROP INDEX IF EXISTS ix_metrics_name_trgm")

    for table in (
        "eval_run_items",
        "eval_runs",
        "eval_cases",
        "eval_datasets",
        "user_feedbacks",
        "llm_egress_audits",
        "chat_messages",
        "query_traces",
        "chat_sessions",
        "cls_policies",
        "rls_policies",
        "domain_permissions",
        "golden_sqls",
        "business_rules",
        "dimensions",
        "metrics",
        "datasets",
        "domains",
        "uploaded_files",
        "datasources",
        "refresh_tokens",
        "user_roles",
        "roles",
        "users",
    ):
        op.drop_table(table)
