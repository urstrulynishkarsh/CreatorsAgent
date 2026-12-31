"""An agent that only shows that workflows work. It calls no model."""

from app.agents.base.base_agent import (
    AgentContext,
    AgentResult,
    AgentTask,
    BaseAgent,
)


class EchoAgent(BaseAgent):
    agent_name = "echo"
    description = "Returns the request unchanged, to check that workflows run."
    capabilities = frozenset({"echo"})
    task_types = frozenset({"echo"})

    async def execute(self, task: AgentTask, context: AgentContext) -> AgentResult:
        return AgentResult(output={"echo": task.user_request})
