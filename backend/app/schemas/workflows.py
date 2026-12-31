"""Requests to workflows, and what they return."""

from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import RunStatus
from app.schemas.creator_input import line, paragraph


class WorkflowRequest(BaseModel):
    """Has no user or profile: they always come from the current user."""

    model_config = ConfigDict(extra="forbid")

    user_request: Annotated[str, paragraph(20_000)]
    task_type: Annotated[str, line(100)]
    # Only needed to choose between several agents for the same task.
    agent_name: Annotated[str, line(100)] | None = None
    # Only for tasks about one file, such as an uploaded video.
    asset_id: UUID | None = None


class ApprovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # From the approval request that the creator saw. A decision that arrives late or
    # twice then cannot be taken for the answer to a newer request.
    approval_id: Annotated[str, line(64)]
    approved: bool
    # The agent can read it.
    comment: Annotated[str, paragraph(2_000)] | None = None


class ApprovalRequest(BaseModel):
    """What the creator is asked to agree to."""

    approval_id: str
    task_id: UUID
    task_type: str
    agent_name: str
    may_have_run: bool = Field(
        description="An earlier attempt was cut off, so the agent may already have"
        " done some or all of this. Check before you approve it again."
    )
    # What the earlier steps produced, which this agent will use.
    previous_results: list[dict[str, Any]]


class WorkflowErrorRead(BaseModel):
    task_id: UUID | None
    agent_name: str | None
    code: str
    message: str


class WorkflowResult(BaseModel):
    workflow_id: UUID
    status: RunStatus
    # The output of the last step, once the workflow has succeeded.
    final_result: dict[str, Any] | None = None
    # The outputs of all finished steps, in order.
    intermediate_results: list[dict[str, Any]] = []
    # Why the workflow failed.
    error: str | None = None
    # Every error on the way, including those that a retry solved.
    errors: list[WorkflowErrorRead] = []
    # Set only while the workflow waits for a decision.
    approval_request: ApprovalRequest | None = None
