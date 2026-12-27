"""Authorized preview of an unsaved definition. Mock rows are post-SQL fixtures."""

import time

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequestError
from app.db.models.semantic import Metric, MetricTrial
from app.modules.datasources.connectors.base import QueryResult
from app.modules.datasources.resolver import ConnectorResolver
from app.modules.nl2sql.compiler import compile_semantic_spec
from app.modules.nl2sql.contracts import SemanticQuerySpec
from app.modules.nl2sql.execution import compute_input, fetch_input, guard_inputs
from app.modules.nl2sql.policy_loader import resolve_dataset_bundle
from app.modules.python_metrics.governance import fingerprint
from app.modules.query_guard import SqlGlotQueryGuardrail, UserSecurityContext
from app.modules.semantic.authz import assert_domain_manage
from app.modules.semantic.schemas import MetricTrialRequest, MetricTrialResult


async def trial(
    payload: MetricTrialRequest,
    ctx: UserSecurityContext,
    session: AsyncSession,
    resolver: ConnectorResolver,
) -> MetricTrialResult:
    start = time.perf_counter()
    config = payload.python_config
    bundle = await resolve_dataset_bundle(
        session,
        user_ctx=ctx,
        dataset_id=payload.dataset_id,
        require_datasource_ready=payload.mode == "real",
    )
    ds = bundle.dataset
    await assert_domain_manage(session, ctx, ds.domain_id)
    if any(c not in {col.get("name") for col in ds.columns_json} for c in payload.group_cols):
        raise BadRequestError("请使用物理列分组", code="PYTHON_GROUP_COLUMNS")
    # Ephemeral, never added to the session. The compiler enforces the same input contract.
    metric = Metric(
        code=payload.code,
        name=payload.code,
        dataset_id=ds.id,
        is_active=True,
        compute_mode="python",
        python_config=config.model_dump(),
        status="certified",
    )
    spec = SemanticQuerySpec(dataset=ds.code, dimensions=payload.group_cols, metrics=[payload.code])
    plan = compile_semantic_spec(
        spec,
        dataset=ds,
        dimensions=[],
        metrics=[metric],
        business_rules=bundle.business_rules,
        dialect=bundle.dialect,
    )
    item = plan.inputs[0]
    query = guard_inputs(plan, bundle, ctx, SqlGlotQueryGuardrail())[0]
    if payload.mode == "real":
        data = await fetch_input(
            resolver(bundle.datasource), query, bundle.datasource.default_timeout_seconds
        )
    else:
        if any(
            set(row) != set(item.columns) or any(isinstance(v, (list, dict)) for v in row.values())
            for row in payload.rows
        ):
            raise BadRequestError(
                "Mock 数据需逐行提供全部分组列和依赖列", code="PYTHON_MOCK_COLUMNS"
            )
        data = QueryResult(
            columns=item.columns,
            rows=[[row[c] for c in item.columns] for row in payload.rows],
            row_count=len(payload.rows),
            duration_ms=0,
        )
    if not data.rows:
        raise BadRequestError("试跑数据不能为空", code="PYTHON_EMPTY_TRIAL")
    result = await compute_input(item, plan.resolved_dimensions, data, [], 0)
    await session.merge(
        MetricTrial(dataset_id=ds.id, code=payload.code, fingerprint=fingerprint(ds, config))
    )
    await session.commit()
    return MetricTrialResult(
        duration_ms=int((time.perf_counter() - start) * 1000),
        input_rows=data.row_count,
        columns=[*plan.resolved_dimensions, payload.code],
        rows=result[:20],
    )
