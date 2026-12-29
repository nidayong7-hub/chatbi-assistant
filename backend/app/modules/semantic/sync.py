"""Bounded dictionary refresh. Only registered tables in the same domain and source."""

import asyncio
import uuid

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlglot import exp

from app.core.errors import BadRequestError, ForbiddenError, NotFoundError, ServiceUnavailableError
from app.db.base import utc_now
from app.db.models.semantic import Dataset, Dimension, DimensionValueEntry
from app.modules.datasources.resolver import ConnectorResolver
from app.modules.nl2sql.execution import fetch_input
from app.modules.nl2sql.policy_loader import resolve_dataset_bundle
from app.modules.query_guard import SqlGlotQueryGuardrail, UserSecurityContext
from app.modules.semantic.authz import assert_domain_manage
from app.modules.semantic.dimensions import normalize
from app.modules.semantic.schemas import SyncResult


def table_name(ds: Dataset) -> str:
    return ".".join(p for p in (ds.source_schema, ds.source_table) if p)


async def sync_values(
    session: AsyncSession,
    dimension_id: uuid.UUID,
    ctx: UserSecurityContext,
    resolver: ConnectorResolver,
) -> SyncResult:
    tenant_id = ctx.effective_tenant_id
    dim = await session.scalar(
        select(Dimension)
        .where(Dimension.id == dimension_id, Dimension.tenant_id == tenant_id)
        .with_for_update()
    )
    if not dim or not dim.is_active:
        raise NotFoundError("维度不存在或已停用", code="DIMENSION_NOT_FOUND")
    ds = await session.scalar(
        select(Dataset).where(Dataset.id == dim.dataset_id, Dataset.tenant_id == tenant_id)
    )
    if not ds or not ds.is_active:
        raise NotFoundError("未找到已启用的数据集", code="DATASET_NOT_FOUND")
    await assert_domain_manage(session, ctx, ds.domain_id)
    if dim.value_mode not in {"enum", "open_entity"}:
        raise BadRequestError("时间维度无需同步", code="INVALID_SYNC_MODE")
    if dim.sync_source_table and dim.sync_source_table != table_name(ds):
        allowed = await session.scalars(
            select(Dataset).where(
                Dataset.tenant_id == tenant_id,
                Dataset.domain_id == ds.domain_id,
                Dataset.datasource_id == ds.datasource_id,
                Dataset.is_active.is_(True),
            )
        )
        matches = [d for d in allowed if table_name(d) == dim.sync_source_table]
        if len(matches) != 1:
            raise ForbiddenError("请选择同域同源已登记的唯一维表", code="SYNC_SOURCE_DENIED")
        ds = matches[0]
    bundle = await resolve_dataset_bundle(session, user_ctx=ctx, dataset_id=ds.id)
    if not bundle.datasource.is_read_only:
        raise ForbiddenError("仅支持验证通过的只读数据源", code="SYNC_READ_ONLY_REQUIRED")
    column = dim.sync_source_column or dim.column_expr.split(".")[-1]
    if column not in {c.get("name") for c in ds.columns_json} or any(
        r.column_name.casefold() == column.casefold() and r.action != "allow"
        for r in bundle.cls_rules
    ):
        raise ForbiddenError("列未登记或受列权限限制", code="SYNC_COLUMN_DENIED")
    sample = dim.value_mode == "enum"
    limit = 51 if sample else max(1, min(20000, dim.sync_max_values))
    col = exp.column(column, quoted=True)
    table = exp.table_(ds.source_table, db=ds.source_schema, quoted=True)
    sql = (
        exp.select(col)
        .distinct()
        .from_(table)
        .where(col.copy().is_(exp.Null()).not_())
        .order_by(col.copy())
        .limit(limit)
    )
    config = bundle.build_guard_config()
    config.max_rows = limit
    guarded = SqlGlotQueryGuardrail().validate_and_rewrite(
        sql.sql(dialect=bundle.dialect),
        user_ctx=ctx,
        dataset_cfg=config,
        source_dialect=bundle.dialect,
    )
    try:
        async with asyncio.timeout(31):
            result = await fetch_input(
                resolver(bundle.datasource), guarded, bundle.datasource.default_timeout_seconds
            )
        values = list(
            dict.fromkeys(
                str(row[0])
                for row in result.rows[:limit]
                if row[0] is not None and str(row[0]).strip()
            )
        )
        if sample:
            return SyncResult(
                sync_status="sampled",
                sample=values[:50],
                truncated=result.truncated or len(result.rows) > 50,
            )
        now = utc_now()
        async with session.begin_nested():
            await session.execute(
                delete(DimensionValueEntry).where(DimensionValueEntry.dimension_id == dim.id)
            )
            if values:
                await session.execute(
                    insert(DimensionValueEntry),
                    [
                        dict(
                            tenant_id=tenant_id,
                            dimension_id=dim.id,
                            canonical_value=v,
                            normalized_value=normalize(v),
                            synced_at=now,
                        )
                        for v in values
                    ],
                )
            dim.last_synced_at = now
            dim.synced_value_count = len(values)
            dim.sync_error = None
            dim.sync_status = "capped" if result.truncated or len(values) >= limit else "success"
    except Exception:
        dim.sync_status = "failed"
        dim.sync_error = "同步失败，请检查只读数据源、字段和超时配置"
        await session.commit()
        raise ServiceUnavailableError("同步失败，原索引已保留", code="VALUE_SYNC_FAILED") from None
    await session.commit()
    return SyncResult(
        sync_status=dim.sync_status,
        synced_value_count=len(values),
        last_synced_at=now,
        truncated=dim.sync_status == "capped",
    )
