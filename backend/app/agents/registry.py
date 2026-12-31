"""The agents that workflows can use."""

import re

from app.agents.base.base_agent import BaseAgent
from app.agents.exceptions import AgentNotFoundError, AgentRegistrationError

# With the length of a plan, this bounds how long a workflow can run.
MAX_RETRIES = 5

# The column agent_runs.agent_name holds 100 characters.
NAME = re.compile(r"[a-z][a-z0-9_]{0,99}")


class AgentRegistry:
    """Register an agent here to make it available. The graph does not change."""

    def __init__(self) -> None:
        self._agents: dict[str, BaseAgent] = {}

    def register(self, agent: BaseAgent) -> None:
        if not isinstance(agent, BaseAgent):
            raise AgentRegistrationError("Register an instance of a BaseAgent subclass")
        _check(agent)
        if agent.agent_name in self._agents:
            raise AgentRegistrationError(f"{agent.agent_name} is already registered")
        self._agents[agent.agent_name] = agent

    def get(self, name: str) -> BaseAgent:
        try:
            return self._agents[name]
        except KeyError:
            raise AgentNotFoundError from None

    def all(self) -> list[BaseAgent]:
        """Return the agents in the order of registration, as the others do."""
        return list(self._agents.values())

    def find_by_capability(self, capability: str) -> list[BaseAgent]:
        return [agent for agent in self.all() if capability in agent.capabilities]

    def find_by_task_type(self, task_type: str) -> list[BaseAgent]:
        return [agent for agent in self.all() if task_type in agent.task_types]

    def select(self, task_type: str, name: str | None = None) -> BaseAgent:
        """Choose the agent for a task.

        Without a name, it is the one that was registered first. Give a name to compare
        several agents on the same task.
        """
        for agent in self.find_by_task_type(task_type):
            if name in (None, agent.agent_name):
                return agent
        raise AgentNotFoundError


def _check(agent: BaseAgent) -> None:
    kind = type(agent).__name__
    for attribute in ("agent_name", "description", "capabilities", "task_types"):
        if not getattr(agent, attribute, None):
            raise AgentRegistrationError(f"{kind} needs {attribute}")
    if not NAME.fullmatch(agent.agent_name):
        raise AgentRegistrationError(
            f"{kind}.agent_name must be lowercase letters, digits, and underscores"
        )
    for attribute in ("capabilities", "task_types"):
        # A plain string would match any of its letters.
        if not isinstance(getattr(agent, attribute), (set, frozenset)):
            raise AgentRegistrationError(f"{kind}.{attribute} must be a set")
    if not 0 <= agent.max_retries <= MAX_RETRIES:
        raise AgentRegistrationError(f"{kind}.max_retries must be 0 to {MAX_RETRIES}")
    if agent.timeout_seconds <= 0:
        raise AgentRegistrationError(f"{kind}.timeout_seconds must be positive")
