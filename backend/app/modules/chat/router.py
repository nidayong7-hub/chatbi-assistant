"""FastAPI router for /api/v1/chat sessions, SSE ask, 0-LLM recompute, feedback, & export."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import ConflictError, ForbiddenError
from app.db.models import ChatSession
from app.db.session import get_db_session
from app.modules.auth.dependencies import require_operation
from app.modules.chat.repository import ChatRepository
from app.modules.chat.schemas import (
    ChatAskRequest,
    ChatFeedbackByBodyRequest,
    ChatFeedbackRequest,
    ChatFeedbackResponse,
    ChatMessageResponse,
    ChatSessionResponse,
    CreateChatSessionRequest,
    DeleteChatSessionResponse,
    HandoffRequest,
    RecomputeResponse,
    SwitchDimension,
    UpdateChatSessionRequest,
)
from app.modules.chat.service import ChatService
from app.modules.dashboards.cache import digest, handoffs
from app.modules.dashboards.layout import load
from app.modules.datasources.resolver import get_connector_resolver
from app.modules.llm_gateway.gateway import LLMGateway
from app.modules.nl2sql.contracts import SemanticQuerySpec, format_sse_event
from app.modules.nl2sql.orchestrator import ConnectorResolver, NL2SQLOrchestrator
from app.modules.nl2sql.switch import read_plan
from app.modules.query_guard.contracts import UserSecurityContext

router = APIRouter(prefix="/chat", tags=["chat"])


def get_chat_service(
    session: AsyncSession = Depends(get_db_session),
    resolver: ConnectorResolver = Depends(get_connector_resolver),
) -> ChatService:
    return ChatService(repo=ChatRepository(session), connector_resolver=resolver)


def get_llm_gateway(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> LLMGateway | None:
    if not settings.llm_api_key and settings.llm_provider != "mock":
        return None
    return LLMGateway(settings=settings, session=session, auto_commit=False)


def get_nl2sql_orchestrator(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    resolver: ConnectorResolver = Depends(get_connector_resolver),
    llm_gateway: LLMGateway | None = Depends(get_llm_gateway),
) -> NL2SQLOrchestrator:
    llm_configured = llm_gateway is not None and (
        bool(settings.llm_api_key) or settings.llm_provider == "mock"
    )
    return NL2SQLOrchestrator(
        session=session,
        connector_resolver=resolver,
        llm_gateway=llm_gateway,
        llm_configured=llm_configured,
        sql_model=settings.llm_model_sql,
        settings=settings,
    )


# ---------------------------------------------------------------------------
# Sessions & Messages CRUD
# ---------------------------------------------------------------------------
@router.post("/sessions", response_model=ChatSessionResponse, status_code=status.HTTP_201_CREATED)
async def create_chat_session(
    payload: CreateChatSessionRequest | HandoffRequest,
    request: Request,
    db: AsyncSession = Depends(get_db_session),
    ctx: UserSecurityContext = Depends(require_operation("chat:ask")),
    service: ChatService = Depends(get_chat_service),
) -> ChatSessionResponse:
    if isinstance(payload, HandoffRequest):
        token = request.headers.get("authorization", "")
        tid = ctx.effective_tenant_id
        item = handoffs.get(
            digest(token, ctx.user_id, payload.handoff_ref, tenant_id=tid),
            consume=True,
            tenant_id=tid,
        )
        if not item:
            raise ConflictError("预填已过期", code="HANDOFF_EXPIRED")
        item_tid, domain, dataset, version, prefill = item
        if item_tid != tid:
            raise ConflictError("预填已过期", code="HANDOFF_EXPIRED")
        board = await load(db, ctx, domain, token)
        board.selection(version, [dataset])
        locked = ChatSession(
            tenant_id=tid,
            user_id=ctx.user_id,
            domain_id=domain,
            dataset_id=dataset,
            dashboard_locked=True,
            title="看板深挖",
        )
        db.add(locked)
        await db.commit()
        return ChatSessionResponse.model_validate(locked).model_copy(
            update=dict(
                prefill=prefill,
                dataset_name=board.public_text(board.bundles[dataset].dataset.name),
                domain_name=board.domain.name,
                domain_code=board.domain.code,
                block_reason=board.reason(),
            )
        )
    sess = await service.create_session(payload, ctx)
    return ChatSessionResponse.model_validate(sess)


@router.get("/sessions", response_model=list[ChatSessionResponse])
async def list_chat_sessions(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: UserSecurityContext = Depends(require_operation("chat:ask")),
    service: ChatService = Depends(get_chat_service),
) -> list[ChatSessionResponse]:
    rows = await service.list_sessions(ctx, limit=limit, offset=offset)
    return [ChatSessionResponse.model_validate(r) for r in rows]


@router.get("/sessions/{session_id}", response_model=ChatSessionResponse)
async def get_chat_session(
    session_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("chat:ask")),
    service: ChatService = Depends(get_chat_service),
) -> ChatSessionResponse:
    sess = await service.get_owned_session(session_id, ctx)
    return ChatSessionResponse.model_validate(sess)


@router.patch("/sessions/{session_id}", response_model=ChatSessionResponse)
async def update_chat_session(
    session_id: uuid.UUID,
    payload: UpdateChatSessionRequest,
    ctx: UserSecurityContext = Depends(require_operation("chat:ask")),
    service: ChatService = Depends(get_chat_service),
) -> ChatSessionResponse:
    sess = await service.update_session(session_id, payload, ctx)
    return ChatSessionResponse.model_validate(sess)


@router.delete("/sessions/{session_id}", response_model=DeleteChatSessionResponse)
async def delete_chat_session(
    session_id: uuid.UUID,
    ctx: UserSecurityContext = Depends(require_operation("chat:ask")),
    service: ChatService = Depends(get_chat_service),
) -> DeleteChatSessionResponse:
    await service.delete_session(session_id, ctx)
    return DeleteChatSessionResponse(id=session_id)


@router.get("/sessions/{session_id}/messages", response_model=list[ChatMessageResponse])
async def list_chat_messages(
    session_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=200),
    ctx: UserSecurityContext = Depends(require_operation("chat:ask")),
    service: ChatService = Depends(get_chat_service),
) -> list[ChatMessageResponse]:
    msgs = await service.list_messages(session_id, ctx, limit=limit)
    return [ChatMessageResponse.model_validate(m) for m in msgs]


# ---------------------------------------------------------------------------
# SSE Ask (supports BOTH /chat/ask and /chat/sessions/{session_id}/ask)
# ---------------------------------------------------------------------------
async def _stream_ask_response(
    *,
    session_id: uuid.UUID | None,
    payload: ChatAskRequest,
    ctx: UserSecurityContext,
    service: ChatService,
    orchestrator: NL2SQLOrchestrator,
    db_session: AsyncSession,
) -> StreamingResponse:
    repo = ChatRepository(db_session)
    target_session_id = session_id or payload.session_id
    if target_session_id is not None:
        chat_sess = await service.get_owned_session(target_session_id, ctx)
    else:
        title = payload.question.strip()[:48] or "新对话"
        chat_sess = await service.create_session(
            CreateChatSessionRequest(
                title=title,
                domain=payload.domain,
                domain_id=payload.domain_id,
            ),
            ctx,
        )

    if chat_sess.dashboard_locked:
        if (
            not chat_sess.domain_id
            or not chat_sess.dataset_id
            or payload.domain_id not in (None, chat_sess.domain_id)
            or payload.dataset_id not in (None, chat_sess.dataset_id)
            or payload.anchored_table
            or payload.dataset_ref
            or payload.datasource_id
            or payload.session_id not in (None, chat_sess.id)
        ):
            raise ForbiddenError("会话范围已锁定", code="SESSION_SCOPE_LOCKED")
        board = await load(db_session, ctx, chat_sess.domain_id, "")
        if chat_sess.dataset_id not in board.bundles or payload.domain not in (
            None,
            board.domain.code,
        ):
            raise ForbiddenError("会话范围已锁定", code="SESSION_SCOPE_LOCKED")
        if board.reason():
            raise ForbiddenError(board.reason(), code="EGRESS_BLOCKED")
        payload = payload.model_copy(
            update={"dataset_id": chat_sess.dataset_id, "domain": board.domain.code}
        )
    # Load latest conversation history for coreference rewrite (chronological order)
    prior_msgs = await repo.list_recent_messages(chat_sess.id, limit=6)
    prior_msgs = [m for m in prior_msgs if (m.metadata_json or {}).get("access_stamp") == ctx.stamp]
    history = [
        {
            "role": m.role,
            "content": m.content
            if m.role == "user" or not (m.metadata_json or {}).get("dataset_id")
            else " ".join((m.metadata_json or {}).get("dimension_anchors", [])),
            "dataset_id": str((m.metadata_json or {}).get("dataset_id") or ""),
        }
        for m in prior_msgs
        if m.role == "user"
        or not (m.metadata_json or {}).get("dataset_id")
        or (m.metadata_json or {}).get("dimension_anchors")
    ]

    # Persist user message immediately
    await repo.create_message(
        session_id=chat_sess.id,
        role="user",
        content=payload.question.strip(),
        metadata_json={
            "access_stamp": ctx.stamp,
            "domain": payload.domain,
            "anchored_table": payload.anchored_table,
        },
    )
    await repo.commit()

    async def _save_assistant(meta: dict[str, Any]) -> None:
        content = str(meta.get("summary") or "")
        if not content and meta.get("status") == "clarification_required":
            clar = meta.get("clarification") or {}
            content = str(clar.get("question") or "请补充澄清信息。")
        elif not content and meta.get("status") == "async_submitted":
            content = f"查询已转入异步队列（job_id={meta.get('job_id', '')}）。"
        trace_id = meta.get("query_trace_id")
        store_meta = {k: v for k, v in meta.items() if k != "query_trace_id"}
        await repo.create_message(
            session_id=chat_sess.id,
            role="assistant",
            content=content,
            metadata_json={**store_meta, "access_stamp": ctx.stamp},
            query_trace_id=trace_id if isinstance(trace_id, uuid.UUID) else None,
        )
        await repo.commit()

    async def _event_gen() -> AsyncIterator[str]:
        track_hint = None if payload.track == "auto" else payload.track
        async for evt in orchestrator.stream_ask(
            question=payload.question.strip(),
            user_ctx=ctx,
            session_id=chat_sess.id,
            domain_code=payload.domain,
            domain_id=payload.domain_id or chat_sess.domain_id,
            datasource_id=payload.datasource_id,
            anchored_table=payload.anchored_table,
            dataset_ref=payload.dataset_ref,
            dataset_id=(
                payload.dataset_id
                if payload.dataset_id is not None
                else (
                    None
                    if (payload.anchored_table or payload.dataset_ref or payload.datasource_id)
                    else chat_sess.dataset_id
                )
            ),
            dataset_id_is_session=(
                payload.dataset_id is None
                and not (payload.anchored_table or payload.dataset_ref or payload.datasource_id)
                and chat_sess.dataset_id is not None
            ),
            track_hint=track_hint,
            history=history,
            clarification_selected=payload.clarification_selected,
            selected_metric_id=payload.selected_metric_id,
            bindings=payload.bindings,
            on_complete=_save_assistant,
        ):
            from sqlalchemy import select

            from app.db.models import AccessState

            revision = await db_session.scalar(
                select(AccessState.revision).where(AccessState.tenant_id == ctx.effective_tenant_id)
            )
            if (revision or 0) != ctx.revision:
                return
            yield format_sse_event(evt)

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/ask")
async def ask_chat(
    payload: ChatAskRequest,
    ctx: UserSecurityContext = Depends(require_operation("chat:ask")),
    service: ChatService = Depends(get_chat_service),
    orchestrator: NL2SQLOrchestrator = Depends(get_nl2sql_orchestrator),
    db_session: AsyncSession = Depends(get_db_session),
) -> StreamingResponse:
    return await _stream_ask_response(
        session_id=None,
        payload=payload,
        ctx=ctx,
        service=service,
        orchestrator=orchestrator,
        db_session=db_session,
    )


@router.post("/sessions/{session_id}/ask")
async def ask_chat_in_session(
    session_id: uuid.UUID,
    payload: ChatAskRequest,
    ctx: UserSecurityContext = Depends(require_operation("chat:ask")),
    service: ChatService = Depends(get_chat_service),
    orchestrator: NL2SQLOrchestrator = Depends(get_nl2sql_orchestrator),
    db_session: AsyncSession = Depends(get_db_session),
) -> StreamingResponse:
    return await _stream_ask_response(
        session_id=session_id,
        payload=payload,
        ctx=ctx,
        service=service,
        orchestrator=orchestrator,
        db_session=db_session,
    )


# ---------------------------------------------------------------------------
# 0-LLM Deterministic Recompute
# ---------------------------------------------------------------------------
@router.post("/recompute", response_model=RecomputeResponse)
async def recompute_track1(
    spec: SemanticQuerySpec | SwitchDimension,
    ctx: UserSecurityContext = Depends(require_operation("chat:ask")),
    service: ChatService = Depends(get_chat_service),
) -> RecomputeResponse:
    if isinstance(spec, SwitchDimension):
        plan = read_plan(spec.recompute_token, ctx.user_id)
        return await service.recompute_spec(plan.spec, ctx, dataset_id=plan.dataset_id)
    return await service.recompute_spec(spec, ctx)


# ---------------------------------------------------------------------------
# Feedback & Export
# ---------------------------------------------------------------------------
@router.post(
    "/messages/{message_id}/feedback",
    response_model=ChatFeedbackResponse,
    status_code=status.HTTP_201_CREATED,
)
async def submit_message_feedback(
    message_id: uuid.UUID,
    payload: ChatFeedbackRequest,
    ctx: UserSecurityContext = Depends(require_operation("chat:ask")),
    service: ChatService = Depends(get_chat_service),
) -> ChatFeedbackResponse:
    fb = await service.submit_feedback(message_id, payload, ctx)
    return ChatFeedbackResponse.model_validate(fb)


@router.post(
    "/feedback",
    response_model=ChatFeedbackResponse,
    status_code=status.HTTP_201_CREATED,
)
async def submit_feedback_body(
    payload: ChatFeedbackByBodyRequest,
    ctx: UserSecurityContext = Depends(require_operation("chat:ask")),
    service: ChatService = Depends(get_chat_service),
) -> ChatFeedbackResponse:
    fb = await service.submit_feedback(payload.chat_message_id, payload, ctx)
    return ChatFeedbackResponse.model_validate(fb)


@router.get("/messages/{message_id}/export")
async def export_message_result(
    message_id: uuid.UUID,
    output_format: Literal["csv", "json"] = Query(default="csv", alias="format"),
    ctx: UserSecurityContext = Depends(require_operation("chat:ask")),
    service: ChatService = Depends(get_chat_service),
) -> Response:
    content, media_type, filename = await service.export_message_result(
        message_id, ctx, output_format=output_format
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
