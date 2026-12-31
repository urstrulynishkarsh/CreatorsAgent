"""Approvals, evaluation results, and audit logs."""

from datetime import datetime
from typing import Any
from uuid import UUID

from app.models.enums import ActorType, ApprovalStatus, EvaluatorType
from app.schemas.base import RecordSchema


class ApprovalRead(RecordSchema):
    id: UUID
    content_item_id: UUID
    requested_by_run_id: UUID | None
    decided_by_user_id: UUID | None
    status: ApprovalStatus
    comment: str | None
    decided_at: datetime | None
    created_at: datetime
    updated_at: datetime


class EvaluationResultRead(RecordSchema):
    id: UUID
    agent_run_id: UUID | None
    content_item_id: UUID | None
    metric: str
    score: float
    evaluator_type: EvaluatorType
    evaluator: str
    details: dict[str, Any]
    created_at: datetime


class AuditLogRead(RecordSchema):
    id: int
    actor_type: ActorType
    user_id: UUID | None
    agent_run_id: UUID | None
    action: str
    entity_type: str | None
    entity_id: str | None
    details: dict[str, Any]
    created_at: datetime
