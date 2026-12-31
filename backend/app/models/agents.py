"""Records of agent work, and what agents know."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey, enum_column
from app.models.enums import (
    MemoryKind,
    MemorySource,
    MemoryStatus,
    ReportType,
    RunStatus,
)

if TYPE_CHECKING:
    from app.models.content import Campaign
    from app.models.creators import CreatorProfile
    from app.models.governance import EvaluationResult

# Length of the vectors in creator_memories.embedding. It must equal the output
# length of the embedding model, which has not been chosen; 1536 is a placeholder.
# It is part of the table definition, so it is not an environment variable: to
# change it, edit this and generate a migration. Embeddings of another length
# cannot be converted, so that migration must clear them and they must be
# recomputed. pgvector can index at most 2000 dimensions in a vector column.
EMBEDDING_DIMENSIONS = 1536


class AgentRun(UUIDPrimaryKey, Timestamps, Base):
    """One execution of an agent, with what is needed to compare and repeat it.

    A workflow is also a run. The attempts of its agents have it as their parent.
    """

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint("finished_at >= started_at", name="times_in_order"),
        CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND cost_usd >= 0",
            name="usage_not_negative",
        ),
        Index(None, "creator_profile_id", "created_at"),
        Index(None, "status", "created_at"),
    )

    creator_profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("creator_profiles.id", ondelete="CASCADE")
    )
    # The run that started this one, when agents delegate work.
    parent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), index=True
    )
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("campaigns.id", ondelete="SET NULL"), index=True
    )
    content_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("content_items.id", ondelete="SET NULL"), index=True
    )
    agent_name: Mapped[str] = mapped_column(String(100))
    status: Mapped[RunStatus] = mapped_column(
        enum_column(RunStatus, "status"), server_default=RunStatus.QUEUED
    )

    # The exact version the provider reports, not an alias such as "latest".
    model_version: Mapped[str | None] = mapped_column(String(200))
    prompt: Mapped[str | None] = mapped_column(Text)
    # Tools, token budget, and enabled components, to compare versions fairly.
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )
    input: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    output: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[str | None] = mapped_column(Text)

    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    # Latency is finished_at - started_at.
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    # Only for workflows: which worker runs it, and until when no other may take over.
    # See app/services/agent_runs.py.
    lease_token: Mapped[uuid.UUID | None]
    lease_expires_at: Mapped[datetime | None]

    creator_profile: Mapped[CreatorProfile] = relationship(back_populates="agent_runs")
    parent_run: Mapped[AgentRun | None] = relationship(
        back_populates="child_runs", remote_side="AgentRun.id"
    )
    child_runs: Mapped[list[AgentRun]] = relationship(
        back_populates="parent_run", passive_deletes=True
    )
    events: Mapped[list[AgentEvent]] = relationship(
        back_populates="agent_run",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="AgentEvent.sequence",
    )
    evaluations: Mapped[list[EvaluationResult]] = relationship(
        back_populates="agent_run",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class AgentEvent(CreatedAt, Base):
    """One step in a run, such as a message or a tool call."""

    __tablename__ = "agent_events"
    __table_args__ = (
        # Also serves reading one run's events in order.
        UniqueConstraint("agent_run_id", "sequence"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    agent_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE")
    )
    sequence: Mapped[int]
    # Free text, because the set of events depends on the agents to come.
    event_type: Mapped[str] = mapped_column(String(64))
    # Remove credentials from tool calls before storing them here.
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )

    agent_run: Mapped[AgentRun] = relationship(back_populates="events")


class CreatorMemory(UUIDPrimaryKey, Timestamps, Base):
    """Something the system remembers about a creator.

    Creators can view, correct, and delete these, so deleting must remove the row
    rather than hide it. Archiving is separate: it keeps the row but takes it out of
    use, and can be undone.
    """

    __tablename__ = "creator_memories"
    __table_args__ = (
        CheckConstraint(
            "(embedding IS NULL) = (embedding_model IS NULL)",
            name="embedding_has_model",
        ),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence_in_range"),
        Index(None, "creator_profile_id", "kind"),
        Index(None, "creator_profile_id", "created_at"),
    )

    creator_profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("creator_profiles.id", ondelete="CASCADE")
    )
    source_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), index=True
    )
    kind: Mapped[MemoryKind] = mapped_column(enum_column(MemoryKind, "kind"))
    source: Mapped[MemorySource] = mapped_column(enum_column(MemorySource, "source"))
    content: Mapped[str] = mapped_column(Text)
    status: Mapped[MemoryStatus] = mapped_column(
        enum_column(MemoryStatus, "status"), server_default=MemoryStatus.ACTIVE
    )
    # From 0 to 1. Null means that nobody has judged it.
    confidence: Mapped[float | None]
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )

    # Nothing computes embeddings yet, so both stay null. Clear both whenever
    # content changes. Add a vector index once there is data to search.
    embedding: Mapped[Any | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    embedding_model: Mapped[str | None] = mapped_column(String(200))

    creator_profile: Mapped[CreatorProfile] = relationship(back_populates="memories")
    source_run: Mapped[AgentRun | None] = relationship()


class ResearchReport(UUIDPrimaryKey, Timestamps, Base):
    """Findings about trends, competitors, an audience, or the creator's own numbers."""

    __tablename__ = "research_reports"
    __table_args__ = (Index(None, "creator_profile_id", "created_at"),)

    creator_profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("creator_profiles.id", ondelete="CASCADE")
    )
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("campaigns.id", ondelete="SET NULL"), index=True
    )
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), index=True
    )
    report_type: Mapped[ReportType] = mapped_column(
        enum_column(ReportType, "report_type")
    )
    title: Mapped[str] = mapped_column(String(500))
    content: Mapped[str] = mapped_column(Text)
    # Where each claim comes from: a list of objects with label, provider, url,
    # retrieved_at, and more. YouTube's data in it expires, see
    # app/services/research_reports.py.
    sources: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )

    creator_profile: Mapped[CreatorProfile] = relationship(
        back_populates="research_reports"
    )
    campaign: Mapped[Campaign | None] = relationship()
    agent_run: Mapped[AgentRun | None] = relationship()
