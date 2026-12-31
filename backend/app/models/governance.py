"""Creator approvals, quality evaluations, and the audit trail."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey, enum_column
from app.models.enums import ActorType, ApprovalStatus, EvaluatorType

if TYPE_CHECKING:
    from app.models.agents import AgentRun
    from app.models.content import ContentItem
    from app.models.creators import User


class Approval(UUIDPrimaryKey, Timestamps, Base):
    """A creator's decision on a content item. Nothing is published without one."""

    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(
            "(status = 'pending') = (decided_at IS NULL)", name="decision_has_time"
        ),
        Index(None, "content_item_id", "created_at"),
        Index(
            "uq_approvals_one_pending_per_item",
            "content_item_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    content_item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("content_items.id", ondelete="CASCADE")
    )
    requested_by_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), index=True
    )
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    status: Mapped[ApprovalStatus] = mapped_column(
        enum_column(ApprovalStatus, "status"), server_default=ApprovalStatus.PENDING
    )
    comment: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None]

    content_item: Mapped[ContentItem] = relationship(back_populates="approvals")
    requested_by_run: Mapped[AgentRun | None] = relationship()
    decided_by: Mapped[User | None] = relationship()


class EvaluationResult(UUIDPrimaryKey, CreatedAt, Base):
    """One score, for a run, a content item, or both."""

    __tablename__ = "evaluation_results"
    __table_args__ = (
        CheckConstraint(
            "agent_run_id IS NOT NULL OR content_item_id IS NOT NULL",
            name="has_subject",
        ),
        Index(None, "metric", "created_at"),
    )

    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True
    )
    content_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("content_items.id", ondelete="CASCADE"), index=True
    )
    # Includes harms such as "clickbait" and "repetitiveness", not only quality.
    metric: Mapped[str] = mapped_column(String(100))
    score: Mapped[float]
    evaluator_type: Mapped[EvaluatorType] = mapped_column(
        enum_column(EvaluatorType, "evaluator_type")
    )
    # Which rater, model version, or rule. Needed to measure agreement.
    evaluator: Mapped[str] = mapped_column(String(200))
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )

    agent_run: Mapped[AgentRun | None] = relationship(back_populates="evaluations")
    content_item: Mapped[ContentItem | None] = relationship(
        back_populates="evaluations"
    )


class AuditLog(CreatedAt, Base):
    """Who did what, and when. Only add rows; never change them.

    Rows outlive the user, the run, and the entity they mention. Never put secrets
    or the text of a memory in details, or deleting the memory would not remove it.
    """

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index(None, "entity_type", "entity_id"),
        Index(None, "user_id", "created_at"),
        Index(None, "created_at"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    actor_type: Mapped[ActorType] = mapped_column(enum_column(ActorType, "actor_type"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), index=True
    )
    # For example "content_item.published".
    action: Mapped[str] = mapped_column(String(100))
    # Text and not a foreign key, so any table can be named and rows can go.
    entity_type: Mapped[str | None] = mapped_column(String(64))
    entity_id: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )

    user: Mapped[User | None] = relationship()
    agent_run: Mapped[AgentRun | None] = relationship()
