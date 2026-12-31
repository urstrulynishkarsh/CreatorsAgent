"""The state that the steps of a workflow share.

LangGraph saves it after every step, so it holds only plain JSON values: ids and times
are text. It is stored unencrypted. Never put credentials in it, and refer to a
creator's memories by id, because deleting a memory does not change saved states.
"""

import operator
from datetime import UTC, datetime
from typing import Annotated, Any, NotRequired, TypedDict
from uuid import UUID

from app.models.enums import ApprovalStatus, RunStatus
from app.schemas.creator_input import check_json

MAX_OUTPUT_LENGTH = 200_000
MAX_OUTPUT_DEPTH = 20

# Catches mistakes. It cannot recognize a secret under another name.
SECRET_NAMES = {
    "password",
    "secret",
    "client_secret",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "authorization",
}


class PlanStep(TypedDict):
    # Stays the same when the step is retried or resumed.
    task_id: str
    task_type: str
    agent_name: str


class StepError(TypedDict):
    task_id: str | None
    agent_name: str | None
    # The name of an AgentError or LLMError.
    code: str
    message: str
    retryable: bool


class WorkflowState(TypedDict):
    # Also the id of the workflow's row in agent_runs, and LangGraph's thread id.
    workflow_id: str
    user_id: str
    creator_profile_id: str

    user_request: str
    task_type: str
    # Set when the request asks for one agent by name.
    requested_agent: str | None
    # The file that the task is about. States from before it existed do not have it.
    asset_id: NotRequired[str | None]

    execution_plan: list[PlanStep]
    # The current step of the plan, and its agent.
    task_id: str | None
    current_agent: str | None

    # Nodes return only what is new in these three, and LangGraph adds it.
    messages: Annotated[list[dict[str, str]], operator.add]
    errors: Annotated[list[StepError], operator.add]
    # The output of each finished step, by task_id.
    intermediate_results: Annotated[dict[str, dict[str, Any]], operator.or_]
    # The output of the last step.
    final_result: dict[str, Any] | None

    # Of the current step.
    retry_count: int
    # How many interrupted attempts the creator knew of when they last approved it.
    known_interruptions: int
    requires_human_approval: bool
    # Null when the current step needs no approval.
    approval_status: str | None

    # A RunStatus, for the whole workflow.
    execution_status: str
    created_at: str
    updated_at: str


def now() -> str:
    return datetime.now(UTC).isoformat()


def initial_state(
    *,
    workflow_id: UUID,
    user_id: UUID,
    creator_profile_id: UUID,
    user_request: str,
    task_type: str,
    requested_agent: str | None,
    asset_id: UUID | None = None,
) -> WorkflowState:
    created_at = now()
    return WorkflowState(
        workflow_id=str(workflow_id),
        user_id=str(user_id),
        creator_profile_id=str(creator_profile_id),
        user_request=user_request,
        task_type=task_type,
        requested_agent=requested_agent,
        asset_id=None if asset_id is None else str(asset_id),
        execution_plan=[],
        task_id=None,
        current_agent=None,
        messages=[{"role": "user", "content": user_request}],
        errors=[],
        intermediate_results={},
        final_result=None,
        retry_count=0,
        known_interruptions=0,
        requires_human_approval=False,
        approval_status=None,
        # .value, because an enum would be saved as a Python object.
        execution_status=RunStatus.RUNNING.value,
        created_at=created_at,
        updated_at=created_at,
    )


def current_step(state: WorkflowState) -> PlanStep:
    return next(
        step for step in state["execution_plan"] if step["task_id"] == state["task_id"]
    )


def next_step(state: WorkflowState) -> PlanStep | None:
    """Return the first step without a result, or None when all are done."""
    done = state["intermediate_results"]
    return next(
        (step for step in state["execution_plan"] if step["task_id"] not in done), None
    )


def results_in_order(state: WorkflowState) -> list[dict[str, Any]]:
    results = state["intermediate_results"]
    return [
        results[step["task_id"]]
        for step in state["execution_plan"]
        if step["task_id"] in results
    ]


def is_awaiting_approval(state: WorkflowState) -> bool:
    return state["approval_status"] == ApprovalStatus.PENDING


def check_output(output: dict[str, Any]) -> None:
    """Raise ValueError or TypeError for output that must not or cannot be saved."""
    check_json(output, max_length=MAX_OUTPUT_LENGTH, max_depth=MAX_OUTPUT_DEPTH)

    def check_names(item: Any) -> None:
        if isinstance(item, dict):
            for key, child in item.items():
                if str(key).lower().replace("-", "_") in SECRET_NAMES:
                    raise ValueError("Credentials must not be saved")
                check_names(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                check_names(child)

    check_names(output)
