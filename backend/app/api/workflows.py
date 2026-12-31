"""Starting and following the workflows of the current user.

They run in the background, so no request waits for an agent. Every function of the
executor takes the current user's id, and treats another user's workflow like one that
does not exist.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.api.llm import UserIdDep
from app.dependencies import InfrastructureDep, WorkflowsDep, limit_rate
from app.errors import error_docs
from app.schemas.agents import AgentEventRead
from app.schemas.workflows import ApprovalDecision, WorkflowRequest, WorkflowResult
from app.services.rate_limit import RateLimit

START_PER_MINUTE = RateLimit("workflow-minute", attempts=10, window_seconds=60)
# Bounds what one account can cost.
START_PER_DAY = RateLimit("workflow-day", attempts=200, window_seconds=24 * 60 * 60)

MAX_BODY_BYTES = 256 * 1024

router = APIRouter(
    prefix="/workflows",
    tags=["workflows"],
    responses=error_docs(401, 404, 422, 503),
    max_body_size=MAX_BODY_BYTES,
)


async def limit_starts(user_id: UserIdDep, infrastructure: InfrastructureDep) -> None:
    await limit_rate(infrastructure, START_PER_MINUTE, str(user_id))
    await limit_rate(infrastructure, START_PER_DAY, str(user_id))


@router.post(
    "",
    summary="Start a workflow",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(limit_starts)],
    responses=error_docs(413, 429),
)
async def start(
    body: WorkflowRequest, user_id: UserIdDep, workflows: WorkflowsDep
) -> WorkflowResult:
    """Returns at once. Ask for the workflow by its `workflow_id` to see how it goes.
    Needs a creator profile."""
    return await workflows.submit(user_id, body)


@router.get("/{workflow_id}", summary="Status and results of a workflow")
async def read(
    workflow_id: UUID, user_id: UserIdDep, workflows: WorkflowsDep
) -> WorkflowResult:
    """With the status `awaiting_approval`, `approval_request` says what for."""
    return await workflows.get(user_id, workflow_id)


@router.get("/{workflow_id}/history", summary="What happened in a workflow")
async def history(
    workflow_id: UUID, user_id: UserIdDep, workflows: WorkflowsDep
) -> list[AgentEventRead]:
    """Oldest first."""
    return await workflows.history(user_id, workflow_id)


@router.post(
    "/{workflow_id}/resume",
    summary="Approve or reject the next agent",
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_docs(409, 413),
)
async def resume(
    workflow_id: UUID,
    body: ApprovalDecision,
    user_id: UserIdDep,
    workflows: WorkflowsDep,
) -> WorkflowResult:
    """Returns at once, and the workflow continues or, if rejected, ends. Returns 409 if
    the approval request was already answered or is not the current one."""
    return await workflows.submit_decision(user_id, workflow_id, body)
