"""ORM models for user feedback and automated NL2SQL evaluation."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, JSONType, TimestampMixin, UUIDPrimaryKeyMixin


class UserFeedback(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "user_feedbacks"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    chat_message_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("chat_messages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    query_trace_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_traces.id", ondelete="SET NULL"),
        nullable=True,
    )
    # 1 = upvote, -1 = downvote
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    corrected_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    promoted_to_golden: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class EvalDataset(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "eval_datasets"

    name: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    domain_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("domains.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="v1")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    cases: Mapped[list[EvalCase]] = relationship(
        back_populates="eval_dataset",
        cascade="all, delete-orphan",
    )


class EvalCase(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "eval_cases"

    eval_dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("eval_datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    dataset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("datasets.id", ondelete="SET NULL"),
        nullable=True,
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    expected_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected_spec_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    expected_result_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    expect_blocked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tags_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)

    eval_dataset: Mapped[EvalDataset] = relationship(back_populates="cases")


class EvalRun(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "eval_runs"

    eval_dataset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("eval_datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    total_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    accuracy: Mapped[float | None] = mapped_column(Float, nullable=True)
    summary_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    triggered_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    items: Mapped[list[EvalRunItem]] = relationship(
        back_populates="eval_run",
        cascade="all, delete-orphan",
    )


class EvalRunItem(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "eval_run_items"

    eval_run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("eval_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    eval_case_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("eval_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    query_trace_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("query_traces.id", ondelete="SET NULL"),
        nullable=True,
    )
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    generated_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    eval_run: Mapped[EvalRun] = relationship(back_populates="items")
