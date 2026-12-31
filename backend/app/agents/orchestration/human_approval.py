"""Pauses a workflow until the creator decides."""

from typing import Any

from langgraph.types import Command, StateSnapshot, interrupt

from app.agents.state import WorkflowState, current_step, now, results_in_order
from app.models.enums import ApprovalStatus, RunStatus
from app.schemas.workflows import ApprovalDecision, ApprovalRequest


async def wait_for_approval(state: WorkflowState) -> dict[str, Any]:
    """The node that comes before every agent with `requires_approval`.

    The first time, interrupt() saves the state and ends the run. When the workflow is
    resumed, this function starts again from the top, and interrupt() returns the
    decision. So nothing before it may have an effect.
    """
    answer = interrupt(
        {
            **current_step(state),
            "may_have_run": state["known_interruptions"] > 0,
            "previous_results": results_in_order(state),
        }
    )
    decision = ApprovalDecision.model_validate(answer)
    changes: dict[str, Any] = {"updated_at": now()}
    if decision.comment:
        changes["messages"] = [{"role": "user", "content": decision.comment}]
    if decision.approved:
        return changes | {
            "approval_status": ApprovalStatus.APPROVED.value,
            "execution_status": RunStatus.RUNNING.value,
        }
    return changes | {
        "approval_status": ApprovalStatus.REJECTED.value,
        "execution_status": RunStatus.CANCELLED.value,
    }


def approval_request(snapshot: StateSnapshot) -> ApprovalRequest | None:
    """Return what the workflow waits for. LangGraph gives every pause its own id."""
    if not snapshot.interrupts:
        return None
    [pause] = snapshot.interrupts
    return ApprovalRequest(approval_id=pause.id, **pause.value)


def resume_with(decision: ApprovalDecision) -> Command:
    return Command(resume={decision.approval_id: decision.model_dump(mode="json")})
