"""A worker for test_workflows_recovery.py, which kills it while an agent runs.

Prints the user's id, and then a line whenever an agent starts.
"""

import asyncio

from app.agents.base.base_agent import AgentContext, AgentResult, AgentTask
from app.agents.orchestration.planning import PlannedTask
from app.agents.state import WorkflowState
from app.config import Settings
from app.services import agent_runs
from tests.workflow_app import running_app
from tests.workflows import REQUEST, make_agent


async def first(task: AgentTask, context: AgentContext) -> AgentResult:
    print("first", flush=True)
    return AgentResult(output={"from": "first"})


async def second(task: AgentTask, context: AgentContext) -> AgentResult:
    print(f"second {context.workflow_id}", flush=True)
    await asyncio.sleep(60)
    raise AssertionError


async def plan(state: WorkflowState) -> list[PlannedTask]:
    return [PlannedTask("greet", "first"), PlannedTask("greet", "second")]


async def main() -> None:
    agent_runs.LEASE_SECONDS = 2.0
    agent_runs.RENEW_SECONDS = 0.2
    agents = [make_agent(first, name="first"), make_agent(second, name="second")]
    async with running_app(Settings(), *agents, planner=plan) as app:
        user_id = await app.create_creator()
        print(user_id, flush=True)
        await app.executor.start(user_id, REQUEST)


if __name__ == "__main__":
    asyncio.run(main())
