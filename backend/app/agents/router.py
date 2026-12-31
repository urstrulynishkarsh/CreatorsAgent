"""Decides which node of the graph comes next.

Each function returns the name of a node. No agent is named here: they all run in the
node RUN_AGENT, which gets them from the registry.
"""

from app.agents.state import WorkflowState, is_awaiting_approval, next_step
from app.models.enums import RunStatus

PLAN = "plan"
SELECT_AGENT = "select_agent"
WAIT_FOR_APPROVAL = "wait_for_approval"
RUN_AGENT = "run_agent"
HANDLE_ERROR = "handle_error"
FINISH = "finish"


def after_plan(state: WorkflowState) -> str:
    return FINISH if _has_ended(state) else SELECT_AGENT


def after_select_agent(state: WorkflowState) -> str:
    if _has_ended(state):
        return FINISH
    return WAIT_FOR_APPROVAL if is_awaiting_approval(state) else RUN_AGENT


def after_approval(state: WorkflowState) -> str:
    return FINISH if _has_ended(state) else RUN_AGENT


def after_run_agent(state: WorkflowState) -> str:
    if is_awaiting_approval(state):
        return WAIT_FOR_APPROVAL
    if state["task_id"] not in state["intermediate_results"]:
        return HANDLE_ERROR
    return SELECT_AGENT if next_step(state) else FINISH


def after_error(state: WorkflowState) -> str:
    return FINISH if _has_ended(state) else RUN_AGENT


def _has_ended(state: WorkflowState) -> bool:
    return state["execution_status"] in (RunStatus.FAILED, RunStatus.CANCELLED)
