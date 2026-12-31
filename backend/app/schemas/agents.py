"""Agent runs and events, creator memory, and research reports."""

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.models.enums import (
    MemoryKind,
    MemorySource,
    MemoryStatus,
    ReportType,
    RunStatus,
)
from app.schemas.base import RecordSchema


class AgentRunRead(RecordSchema):
    id: UUID
    creator_profile_id: UUID
    parent_run_id: UUID | None
    campaign_id: UUID | None
    content_item_id: UUID | None
    agent_name: str
    status: RunStatus
    model_version: str | None
    prompt: str | None
    config: dict[str, Any]
    input: dict[str, Any] | None
    output: dict[str, Any] | None
    error: str | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Decimal | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AgentEventRead(RecordSchema):
    id: int
    agent_run_id: UUID
    sequence: int
    event_type: str
    payload: dict[str, Any]
    created_at: datetime


class CreatorMemoryRead(RecordSchema):
    """Leaves out the embedding, which is large and means nothing to a person."""

    id: UUID
    creator_profile_id: UUID
    source_run_id: UUID | None
    kind: MemoryKind
    source: MemorySource
    content: str
    status: MemoryStatus
    confidence: float | None
    details: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class ResearchReportRead(RecordSchema):
    id: UUID
    creator_profile_id: UUID
    campaign_id: UUID | None
    agent_run_id: UUID | None
    report_type: ReportType
    title: str
    content: str
    sources: list[dict[str, Any]]
    created_at: datetime
    updated_at: datetime
