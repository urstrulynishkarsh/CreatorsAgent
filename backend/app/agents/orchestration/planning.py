"""Decides which tasks a request needs."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.agents.state import WorkflowState

MAX_PLAN_STEPS = 20


@dataclass(frozen=True)
class PlannedTask:
    task_type: str
    # None leaves the choice to the registry.
    agent_name: str | None = None


# Returns the tasks in the order in which they must run. May raise AgentError or LLMError.
Planner = Callable[[WorkflowState], Awaitable[list[PlannedTask]]]


async def plan_single_task(state: WorkflowState) -> list[PlannedTask]:
    """Do just what was asked. A planner with more steps can replace this."""
    return [PlannedTask(state["task_type"], state["requested_agent"])]
