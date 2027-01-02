"""Regression tests for semantic embedding sync feedback, safe reasons, and access gating."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.core.config import Settings
from app.db.models.datasources import DataSource
from app.db.models.semantic import (
    BusinessRule,
    Dataset,
    Dimension,
    Domain,
    GoldenSQL,
    Metric,
    SemanticEmbedding,
)
from app.db.models.tenant import DEFAULT_TENANT_ID
from app.modules.auth.dependencies import get_current_user_context
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.semantic.embeddings.config import EmbeddingProfile
from app.modules.semantic.embeddings.indexer import (
    SemanticEmbeddingIndexer,
    list_embedding_entries,
)
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


class _DeterministicProvider:
    def __init__(self, dim: int = 4, *, is_external: bool = False) -> None:
        self.profile = EmbeddingProfile(
            provider="openai_compatible",
            endpoint_url="http://localhost:11434/v1/embeddings",
            model_name="test-sync-model",
            model_version="v1",
            dimension=dim,
            send_dimensions_param=False,
            allow_external=False,
            is_external_endpoint=is_external,
            timeout_seconds=10.0,
            batch_size=8,
            max_retries=0,
            api_key_source="none",
        )
        self.calls: list[str] = []

    async def embed_texts(
        self,
        texts: list[str],
        *,
        content_kind: str = "schema",
        no_egress: bool = False,
    ) -> list[list[float]]:
        self.calls.extend(texts)
        return [[0.5, 0.5, 0.5, 0.5][: self.profile.dimension] for _ in texts]


@pytest.mark.asyncio
async def test_sync_reports_skip_reason_counts_and_safe_messages_without_leaking_fields(
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    suffix = uuid.uuid4().hex[:6]
    secret_col = f"secret_ssn_{suffix}"

    src = DataSource(
        tenant_id=DEFAULT_TENANT_ID,
        name=f"Sync Test PG {suffix}",
        engine_type="postgresql",
        connection_meta_json={
            "host": "localhost",
            "port": 5432,
            "database": "test_db",
            "no_egress": False,
        },
        credentials_encrypted="v1:dummy",
        encryption_key_version="v1",
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    dom = Domain(
        tenant_id=DEFAULT_TENANT_ID,
        code=f"dom_sync_{suffix}",
        name="同步反馈测试域",
        is_active=True,
    )
    db_session.add_all([src, dom])
    await db_session.flush()

    ds = Dataset(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom.id,
        datasource_id=src.id,
        code=f"ds_sync_{suffix}",
        name="订单测试集",
        source_table=f"orders_{suffix}",
        is_active=True,
        columns_json=[
            {"name": "order_id", "type": "bigint", "role": "id"},
            {"name": "amount", "type": "numeric", "role": "measure"},
            {"name": "region", "type": "text", "role": "dimension"},
            {"name": secret_col, "type": "text", "role": "pii"},
        ],
    )
    db_session.add(ds)
    await db_session.flush()

    from tests.access_helpers import grant_dataset_policy

    await grant_dataset_policy(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        role_name="analyst",
        dataset=ds,
        column_overrides={
            "order_id": "allow",
            "amount": "allow",
            "region": "allow",
            secret_col: "deny",
        },
    )

    # Eligible metric
    metric_ok = Metric(
        tenant_id=DEFAULT_TENANT_ID,
        dataset_id=ds.id,
        code=f"m_ok_{suffix}",
        name="订单金额",
        expression_sql="SUM(amount)",
        agg_type="SUM",
        status="certified",
        is_active=True,
    )
    # Restricted metadata rule referencing a sensitive/restricted column name
    rule_restricted = BusinessRule(
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom.id,
        dataset_id=ds.id,
        code=f"r_restr_{suffix}",
        title="敏感规则",
        rule_type="default_filter",
        rule_text=f"过滤包含 {secret_col} 的记录",
        is_active=True,
    )
    # Eligible dimension
    dim_ok = Dimension(
        tenant_id=DEFAULT_TENANT_ID,
        dataset_id=ds.id,
        code=f"d_ok_{suffix}",
        name="区域",
        column_expr="region",
        value_mode="enum",
        enum_values_json=["华东", "华南"],
        is_active=True,
    )
    # Unverified golden SQL -> unverified_or_ineligible
    golden_draft = GoldenSQL(
        tenant_id=DEFAULT_TENANT_ID,
        dataset_id=ds.id,
        code=f"g_draft_{suffix}",
        question="草稿标准问答",
        sql_text="SELECT SUM(amount) FROM orders",
        status="draft",
        is_verified=False,
    )
    db_session.add_all([metric_ok, rule_restricted, dim_ok, golden_draft])
    await db_session.flush()

    # Seed stale ready vector for the restricted rule to confirm sync invalidates it safely.
    db_session.add(
        SemanticEmbedding(
            tenant_id=DEFAULT_TENANT_ID,
            entity_type="business_rule",
            entity_id=rule_restricted.id,
            domain_id=dom.id,
            dataset_id=ds.id,
            provider="local",
            model_name="test-sync-model",
            model_version="v1",
            dimension=4,
            content_hash="oldhash",
            status="ready",
            embedding=[0.1, 0.2, 0.3, 0.4],
        )
    )
    await db_session.commit()

    provider = _DeterministicProvider()
    indexer = SemanticEmbeddingIndexer(session=db_session, provider=provider)  # type: ignore[arg-type]

    # First sync embeds eligible items and invalidates restricted rule with safe message
    rep1 = await indexer.sync(
        mode="incremental",
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom.id,
    )
    payload1 = rep1.to_dict()
    assert payload1["embedded_count"] == 3  # dataset, metric, dimension
    assert payload1["skipped_ineligible"] == 2  # restricted rule + draft golden
    assert payload1["skip_reason_counts"] == {
        "restricted_metadata": 1,
        "unverified_or_ineligible": 1,
    }
    assert payload1["invalidated_count"] == 1
    assert payload1["failed_count"] == 0
    assert secret_col not in str(payload1)

    row_rule = (
        await db_session.execute(
            select(SemanticEmbedding).where(
                SemanticEmbedding.entity_type == "business_rule",
                SemanticEmbedding.entity_id == rule_restricted.id,
            )
        )
    ).scalar_one()
    assert row_rule.status == "invalidated"
    assert row_rule.embedding is None
    assert row_rule.error_code == "RESTRICTED_METADATA"
    assert row_rule.error_message is not None
    assert "受限" in row_rule.error_message
    assert secret_col not in row_rule.error_message

    # Second incremental sync updates 0 items and still surfaces skip_reason_counts accurately
    rep2 = await indexer.sync(
        mode="incremental",
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom.id,
    )
    payload2 = rep2.to_dict()
    assert payload2["embedded_count"] == 0
    assert payload2["skipped_unchanged"] == 3
    assert payload2["skipped_ineligible"] == 2
    assert payload2["skip_reason_counts"] == {
        "restricted_metadata": 1,
        "unverified_or_ineligible": 1,
    }
    assert payload2["failed_count"] == 0

    settings_local = test_settings.model_copy(
        update={
            "embedding_provider": "openai_compatible",
            "embedding_api_base_url": "http://localhost:11434/v1",
            "embedding_model": "test-sync-model",
            "embedding_model_version": "v1",
            "embedding_dim": 4,
            "embedding_allow_external": False,
        }
    )
    entries = await list_embedding_entries(
        db_session,
        settings_local,
        tenant_id=DEFAULT_TENANT_ID,
        domain_id=dom.id,
        entity_type="business_rule",
    )
    assert entries["total"] == 1
    item: dict[str, Any] = entries["items"][0]
    assert item["status"] == "invalidated"
    assert item["error_code"] == "RESTRICTED_METADATA"
    assert "受限" in str(item["error_message"])
    assert secret_col not in str(item["error_message"])


@pytest.mark.asyncio
async def test_embeddings_sync_and_entries_require_governance_manage(
    client: AsyncClient,
    test_app: Any,
) -> None:
    analyst_ctx = UserSecurityContext(
        user_id=uuid.uuid4(),
        username="analyst_user",
        email="analyst@example.com",
        tenant_id=DEFAULT_TENANT_ID,
        roles=["analyst"],
        allowed_domain_ids=[],
        capabilities=["semantic:read", "chat:ask"],
    )

    async def _override_user() -> UserSecurityContext:
        return analyst_ctx

    test_app.dependency_overrides[get_current_user_context] = _override_user
    try:
        r_entries = await client.get("/api/v1/semantic/embeddings/entries")
        assert r_entries.status_code == 403
        r_sync = await client.post(
            "/api/v1/semantic/embeddings/sync",
            json={"mode": "incremental", "domain_id": str(uuid.uuid4())},
        )
        assert r_sync.status_code == 403
    finally:
        test_app.dependency_overrides.pop(get_current_user_context, None)
