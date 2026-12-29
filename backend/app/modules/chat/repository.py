"""Repository for chat sessions, messages, and user feedback."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.chat import ChatMessage, ChatSession
from app.db.models.eval import UserFeedback
from app.db.models.tenant import DEFAULT_TENANT_ID


class ChatRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @property
    def session(self) -> AsyncSession:
        return self._session

    async def create_session(
        self,
        *,
        tenant_id: uuid.UUID = DEFAULT_TENANT_ID,
        user_id: uuid.UUID,
        title: str,
        domain_id: uuid.UUID | None = None,
        dataset_id: uuid.UUID | None = None,
        uploaded_file_id: uuid.UUID | None = None,
    ) -> ChatSession:
        obj = ChatSession(
            tenant_id=tenant_id,
            user_id=user_id,
            title=title,
            domain_id=domain_id,
            dataset_id=dataset_id,
            uploaded_file_id=uploaded_file_id,
            status="active",
        )
        self._session.add(obj)
        await self._session.flush()
        return obj

    async def get_session_by_id(
        self, session_id: uuid.UUID, *, tenant_id: uuid.UUID | None = None
    ) -> ChatSession | None:
        stmt = select(ChatSession).where(ChatSession.id == session_id)
        if tenant_id is not None:
            stmt = stmt.where(ChatSession.tenant_id == tenant_id)
        res = await self._session.execute(stmt)
        return res.scalar_one_or_none()

    async def list_sessions(
        self,
        *,
        tenant_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ChatSession]:
        stmt = (
            select(ChatSession)
            .order_by(ChatSession.updated_at.desc(), ChatSession.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        if tenant_id is not None:
            stmt = stmt.where(ChatSession.tenant_id == tenant_id)
        if user_id is not None:
            stmt = stmt.where(ChatSession.user_id == user_id)
        return list((await self._session.execute(stmt)).scalars().all())

    async def delete_session(self, obj: ChatSession) -> None:
        await self._session.delete(obj)
        await self._session.flush()

    async def create_message(
        self,
        *,
        session_id: uuid.UUID,
        role: str,
        content: str,
        metadata_json: dict[str, Any] | None = None,
        query_trace_id: uuid.UUID | None = None,
    ) -> ChatMessage:
        msg = ChatMessage(
            session_id=session_id,
            role=role,
            content=content,
            metadata_json=metadata_json or {},
            query_trace_id=query_trace_id,
        )
        self._session.add(msg)
        await self._session.flush()
        return msg

    async def get_message_by_id(self, message_id: uuid.UUID) -> ChatMessage | None:
        res = await self._session.execute(select(ChatMessage).where(ChatMessage.id == message_id))
        return res.scalar_one_or_none()

    async def list_messages(
        self,
        session_id: uuid.UUID,
        *,
        limit: int = 100,
    ) -> list[ChatMessage]:
        stmt = (
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.created_at.asc())
            .limit(limit)
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def list_recent_messages(
        self,
        session_id: uuid.UUID,
        *,
        limit: int = 6,
    ) -> list[ChatMessage]:
        """Return the latest N messages ordered chronologically (oldest -> newest)."""
        stmt = (
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.created_at.desc())
            .limit(limit)
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        rows.reverse()
        return rows

    async def get_feedback_by_user_message(
        self,
        *,
        user_id: uuid.UUID,
        message_id: uuid.UUID,
    ) -> UserFeedback | None:
        stmt = select(UserFeedback).where(
            UserFeedback.user_id == user_id,
            UserFeedback.chat_message_id == message_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_feedback(
        self,
        *,
        tenant_id: uuid.UUID = DEFAULT_TENANT_ID,
        user_id: uuid.UUID,
        chat_message_id: uuid.UUID,
        query_trace_id: uuid.UUID | None,
        rating: int,
        reason_code: str | None = None,
        comment: str | None = None,
        corrected_sql: str | None = None,
    ) -> UserFeedback:
        fb = UserFeedback(
            tenant_id=tenant_id,
            user_id=user_id,
            chat_message_id=chat_message_id,
            query_trace_id=query_trace_id,
            rating=rating,
            reason_code=reason_code,
            comment=comment,
            corrected_sql=corrected_sql,
        )
        self._session.add(fb)
        await self._session.flush()
        return fb

    async def commit(self) -> None:
        await self._session.commit()

    async def refresh(self, obj: Any) -> None:
        await self._session.refresh(obj)
