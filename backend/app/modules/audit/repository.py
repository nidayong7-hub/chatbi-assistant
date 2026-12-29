"""Repository for querying and recording QueryTrace, QueryTraceStep, and LLMEgressAudit."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.audit import LLMEgressAudit, QueryTrace, QueryTraceStep
from app.db.models.auth import User


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_trace(
        self,
        trace: QueryTrace,
        steps: list[QueryTraceStep] | None = None,
    ) -> QueryTrace:
        self._session.add(trace)
        await self._session.flush()
        if steps:
            for idx, step in enumerate(steps):
                step.query_trace_id = trace.id
                if step.step_order == 0:
                    step.step_order = idx + 1
                self._session.add(step)
            await self._session.flush()
        return trace

    async def get_trace_by_id(
        self, trace_id: uuid.UUID, *, tenant_id: uuid.UUID | None = None
    ) -> QueryTrace | None:
        stmt = select(QueryTrace).where(QueryTrace.id == trace_id)
        if tenant_id is not None:
            stmt = stmt.where(QueryTrace.tenant_id == tenant_id)
        res = await self._session.execute(stmt)
        return res.scalar_one_or_none()

    async def list_traces(
        self,
        *,
        tenant_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
        access_stamp: str | None = None,
        execution_status: str | None = None,
        track: str | None = None,
        datasource_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[QueryTrace], int]:
        filters = []
        if tenant_id is not None:
            filters.append(QueryTrace.tenant_id == tenant_id)
        if access_stamp is not None:
            filters.append(QueryTrace.access_stamp == access_stamp)
        if user_id is not None:
            filters.append(QueryTrace.user_id == user_id)
        if execution_status:
            filters.append(QueryTrace.execution_status == execution_status)
        if track:
            filters.append(QueryTrace.track == track)
        if datasource_id is not None:
            filters.append(QueryTrace.datasource_id == datasource_id)

        count_stmt = select(func.count(QueryTrace.id))
        items_stmt = select(QueryTrace).order_by(QueryTrace.created_at.desc())
        if filters:
            count_stmt = count_stmt.where(*filters)
            items_stmt = items_stmt.where(*filters)

        total = int((await self._session.execute(count_stmt)).scalar() or 0)
        items_stmt = items_stmt.limit(limit).offset(offset)
        items = list((await self._session.execute(items_stmt)).scalars().all())
        return items, total

    async def list_steps_for_traces(
        self, trace_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, list[QueryTraceStep]]:
        if not trace_ids:
            return {}
        res = await self._session.execute(
            select(QueryTraceStep)
            .where(QueryTraceStep.query_trace_id.in_(trace_ids))
            .order_by(QueryTraceStep.step_order.asc(), QueryTraceStep.created_at.asc())
        )
        grouped: dict[uuid.UUID, list[QueryTraceStep]] = {tid: [] for tid in trace_ids}
        for step in res.scalars().all():
            grouped.setdefault(step.query_trace_id, []).append(step)
        return grouped

    async def list_egress_for_traces(
        self, trace_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, list[LLMEgressAudit]]:
        if not trace_ids:
            return {}
        res = await self._session.execute(
            select(LLMEgressAudit)
            .where(LLMEgressAudit.query_trace_id.in_(trace_ids))
            .order_by(LLMEgressAudit.created_at.asc())
        )
        grouped: dict[uuid.UUID, list[LLMEgressAudit]] = {tid: [] for tid in trace_ids}
        for item in res.scalars().all():
            if item.query_trace_id is not None:
                grouped.setdefault(item.query_trace_id, []).append(item)
        return grouped

    async def get_usernames(self, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
        if not user_ids:
            return {}
        res = await self._session.execute(
            select(User.id, User.display_name, User.username).where(User.id.in_(user_ids))
        )
        return {row[0]: str(row[1] or row[2]) for row in res.all()}

    async def commit(self) -> None:
        await self._session.commit()
