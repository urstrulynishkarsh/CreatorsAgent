"""Agents and stores that the workflow tests share."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from app.agents.base.base_agent import (
    AgentContext,
    AgentResult,
    AgentServices,
    AgentTask,
    BaseAgent,
)
from app.agents.registry import AgentRegistry
from app.models import AgentEvent, AgentRun
from app.models.enums import RunStatus
from app.schemas.workflows import ApprovalDecision, WorkflowRequest, WorkflowResult
from app.services.agent_runs import EarlierAttempts, Lease, LeaseLostError

REQUEST = WorkflowRequest(user_request="Say hello", task_type="greet")

Behaviour = Callable[[AgentTask, AgentContext], Awaitable[AgentResult]]


def make_agent(
    behaviour: Behaviour | None = None, name: str = "greeter", **attributes: Any
) -> BaseAgent:
    """An agent for the task "greet" that does whatever the test needs."""

    async def greet(task: AgentTask, context: AgentContext) -> AgentResult:
        return AgentResult(output={"text": "Hello"}, message="Done")

    async def execute(
        self: BaseAgent, task: AgentTask, context: AgentContext
    ) -> AgentResult:
        return await (behaviour or greet)(task, context)

    defaults: dict[str, Any] = {
        "agent_name": name,
        "description": "Greets.",
        "capabilities": frozenset({"greeting"}),
        "task_types": frozenset({"greet"}),
        "execute": execute,
    }
    return type("TestAgent", (BaseAgent,), defaults | attributes)()


def make_registry(*agents: BaseAgent) -> AgentRegistry:
    registry = AgentRegistry()
    for agent in agents:
        registry.register(agent)
    return registry


NO_SERVICES = AgentServices(
    llm=None, session_factory=None, research=None, analytics=None, video=None
)


class FakeRunStore:
    """Keeps in memory what AgentRunStore writes to PostgreSQL."""

    def __init__(self) -> None:
        self.user_id = uuid.uuid4()
        self.profile_id = uuid.uuid4()
        self.workflows: dict[UUID, AgentRun] = {}
        self.attempts: list[dict[str, Any]] = []
        self.events: list[AgentEvent] = []

    async def get_profile_id(self, user_id: UUID) -> UUID | None:
        return self.profile_id if user_id == self.user_id else None

    async def create_workflow(
        self, profile_id: UUID, input: dict[str, Any]
    ) -> tuple[AgentRun, Lease]:
        run = AgentRun(
            id=uuid.uuid4(),
            creator_profile_id=profile_id,
            status=RunStatus.RUNNING,
            input=input,
            lease_token=uuid.uuid4(),
        )
        self.workflows[run.id] = run
        return run, Lease(run.id, run.lease_token)

    async def get_workflow(self, user_id: UUID, workflow_id: UUID) -> AgentRun | None:
        return self.workflows.get(workflow_id) if user_id == self.user_id else None

    async def claim_workflow(self, workflow_id: UUID, *, awaiting: bool) -> Lease | None:
        run = self.workflows[workflow_id]
        if not awaiting or run.status != RunStatus.AWAITING_APPROVAL:
            return None
        run.status = RunStatus.RUNNING
        run.lease_token = uuid.uuid4()
        return Lease(workflow_id, run.lease_token)

    async def check_lease(self, lease: Lease) -> None:
        run = self.workflows.get(lease.workflow_id)
        if run is None or run.lease_token != lease.token:
            raise LeaseLostError

    renew_lease = release_lease = check_lease

    async def update_workflow(
        self, lease: Lease, status: RunStatus, **values: Any
    ) -> None:
        await self.check_lease(lease)
        run = self.workflows[lease.workflow_id]
        run.status = status
        run.error = values.get("error")
        run.lease_token = None

    async def get_earlier_attempts(self, lease: Lease, task_id: UUID) -> EarlierAttempts:
        same = [item for item in self.attempts if item["task_id"] == task_id]
        return EarlierAttempts(total=len(same))

    async def start_attempt(self, lease: Lease, **values: Any) -> UUID:
        await self.check_lease(lease)
        self.attempts.append(values | {"id": uuid.uuid4()})
        return self.attempts[-1]["id"]

    async def finish_attempt(
        self, lease: Lease, run_id: UUID, llm_calls: list[Any], **values: Any
    ) -> None:
        await self.check_lease(lease)
        attempt = next(item for item in self.attempts if item["id"] == run_id)
        attempt.update(values, llm_calls=list(llm_calls))

    async def add_event(
        self, lease: Lease, event_type: str, payload: dict[str, Any]
    ) -> None:
        await self.check_lease(lease)
        self.events.append(AgentEvent(event_type=event_type, payload=payload))

    async def list_events(self, workflow_id: UUID) -> list[AgentEvent]:
        return []


def decide(result: WorkflowResult, approved: bool = True, **values: Any) -> ApprovalDecision:
    """Answer the approval request that the workflow waits for."""
    approval_id = result.approval_request.approval_id
    return ApprovalDecision(approval_id=approval_id, approved=approved, **values)
