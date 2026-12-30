"""FastAPI HTTP router for /api/v1/audit/traces."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ForbiddenError, NotFoundError
from app.db.session import get_db_session
from app.modules.audit.projection import can_view_dev_trace, project_trace_detail
from app.modules.audit.repository import AuditRepository
from app.modules.audit.schemas import AuditTraceDetailResponse, AuditTraceListResponse
from app.modules.auth.dependencies import require_operation
from app.modules.query_guard.contracts import UserSecurityContext

router = APIRouter(prefix="/audit", tags=["audit"])


def get_audit_repository(
    session: AsyncSession = Depends(get_db_session),
) -> AuditRepository:
    return AuditRepository(session)


@router.get("/traces", response_model=AuditTraceListResponse)
async def list_audit_traces(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    status: str | None = Query(default=None),
    track: str | None = Query(default=None),
    datasource_id: uuid.UUID | None = Query(default=None),
    ctx: UserSecurityContext = Depends(require_operation("trace:read")),
    repo: AuditRepository = Depends(get_audit_repository),
) -> AuditTraceListResponse:
    include_dev = can_view_dev_trace(ctx)
    can_audit_all = ctx.permits("governance:manage")
    scoped_user_id = None if can_audit_all else ctx.user_id
    scoped_access_stamp = None if can_audit_all else ctx.stamp

    traces, total = await repo.list_traces(
        tenant_id=ctx.effective_tenant_id,
        user_id=scoped_user_id,
        access_stamp=scoped_access_stamp,
        execution_status=status,
        track=track,
        datasource_id=datasource_id,
        limit=limit,
        offset=offset,
    )
    trace_ids = [t.id for t in traces]
    steps_map = await repo.list_steps_for_traces(trace_ids)
    egress_map = await repo.list_egress_for_traces(trace_ids) if include_dev else {}
    usernames = await repo.get_usernames({t.user_id for t in traces})

    items = [
        project_trace_detail(
            t,
            user_name=usernames.get(t.user_id, str(t.user_id)),
            steps=steps_map.get(t.id, []),
            egress_audits=egress_map.get(t.id, []),
            include_dev=include_dev,
        )
        for t in traces
    ]
    return AuditTraceListResponse(items=items, total=total)


@router.get("/traces/{trace_id}", response_model=AuditTraceDetailResponse)
async def get_audit_trace_detail(
    trace_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("trace:read")),
    repo: AuditRepository = Depends(get_audit_repository),
) -> AuditTraceDetailResponse:
    trace = await repo.get_trace_by_id(trace_id, tenant_id=ctx.effective_tenant_id)
    if trace is None:
        raise NotFoundError("Audit trace not found", code="TRACE_NOT_FOUND")

    include_dev = can_view_dev_trace(ctx)
    if not ctx.permits("governance:manage") and (
        trace.user_id != ctx.user_id or trace.access_stamp != ctx.stamp
    ):
        raise ForbiddenError(
            "You do not have access to this audit trace",
            code="TRACE_FORBIDDEN",
        )

    steps_map = await repo.list_steps_for_traces([trace.id])
    egress_map = await repo.list_egress_for_traces([trace.id]) if include_dev else {}
    usernames = await repo.get_usernames({trace.user_id})

    return project_trace_detail(
        trace,
        user_name=usernames.get(trace.user_id, str(trace.user_id)),
        steps=steps_map.get(trace.id, []),
        egress_audits=egress_map.get(trace.id, []),
        include_dev=include_dev,
    )
