"""Workflows with their states and runs in a temporary PostgreSQL database.

Skipped unless RUN_POSTGRES_TESTS=1.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app import main
from app.agents.base.base_agent import (
    AgentContext,
    AgentResult,
    AgentTask,
    BaseAgent,
)
from app.agents.exceptions import (
    WorkflowConflictError,
    WorkflowNotFoundError,
    WorkflowUnavailableError,
)
from app.agents.orchestration.planning import PlannedTask
from app.agents.state import WorkflowState
from app.config import Settings
from app.llm.schemas import LLMResponse, TokenUsage
from app.models import CreatorProfile, User
from app.models.enums import RunStatus
from app.schemas.workflows import ApprovalDecision, WorkflowRequest
from app.services import profiles
from tests.postgres import needs_postgres
from tests.workflow_app import running_app
from tests.workflows import REQUEST, decide, make_agent

pytestmark = needs_postgres

ANY_DECISION = ApprovalDecision(approval_id="0", approved=True)


async def two_greetings(state: WorkflowState) -> list[PlannedTask]:
    return [PlannedTask("greet", "first"), PlannedTask("greet", "second")]


def test_a_workflow_continues_after_a_restart(database: Settings) -> None:
    calls: list[str] = []

    def agent(name: str, **attributes: Any) -> BaseAgent:
        async def note(task: AgentTask, context: AgentContext) -> AgentResult:
            calls.append(name)
            return AgentResult(output={"from": name, "after": task.previous_results})

        return make_agent(note, name=name, **attributes)

    def agents() -> list[BaseAgent]:
        return [agent("first"), agent("second", requires_approval=True)]

    async def before() -> tuple[UUID, UUID]:
        async with running_app(database, *agents(), planner=two_greetings) as app:
            user_id = await app.create_creator()
            paused = await app.executor.start(user_id, REQUEST)
            assert paused.status == RunStatus.AWAITING_APPROVAL
            return user_id, paused.workflow_id

    async def after(user_id: UUID, workflow_id: UUID) -> None:
        async with running_app(database, *agents(), planner=two_greetings) as app:
            waiting = await app.executor.get(user_id, workflow_id)
            assert waiting.approval_request.previous_results == [
                {"from": "first", "after": []}
            ]
            done = await app.executor.resume(user_id, workflow_id, decide(waiting))
            assert done.status == RunStatus.SUCCEEDED
            assert done.final_result["after"] == [{"from": "first", "after": []}]

            events = await app.executor.history(user_id, workflow_id)
            assert [event.sequence for event in events] == list(range(1, len(events) + 1))
            assert [event.event_type for event in events] == [
                "plan",
                "select_agent",
                "run_agent",
                "select_agent",
                "approval_requested",
                "wait_for_approval",
                "run_agent",
                "finish",
            ]
            assert events[5].payload["approval_status"] == "approved"

    asyncio.run(after(*asyncio.run(before())))
    assert calls == ["first", "second"]


def test_a_decision_is_carried_out_only_once(database: Settings) -> None:
    calls = 0

    async def count(task: AgentTask, context: AgentContext) -> AgentResult:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return AgentResult(output={})

    async def main() -> list[Any]:
        agent = make_agent(count, requires_approval=True)
        async with running_app(database, agent) as app:
            user_id = await app.create_creator()
            paused = await app.executor.start(user_id, REQUEST)
            return await asyncio.gather(
                *(
                    app.executor.resume(user_id, paused.workflow_id, decide(paused))
                    for _ in range(5)
                ),
                return_exceptions=True,
            )

    outcomes = asyncio.run(main())
    assert calls == 1
    assert sum(isinstance(item, WorkflowConflictError) for item in outcomes) == 4


def test_a_lost_workflow_repeats_only_the_unfinished_step(database: Settings) -> None:
    calls: list[str] = []
    is_broken = False
    is_working = asyncio.Event()

    async def first(task: AgentTask, context: AgentContext) -> AgentResult:
        calls.append("first")
        return AgentResult(output={})

    async def second(task: AgentTask, context: AgentContext) -> AgentResult:
        calls.append("second")
        if is_broken:
            is_working.set()
            await asyncio.sleep(60)
        return AgentResult(output={})

    async def main() -> None:
        nonlocal is_broken
        agents = [make_agent(first, name="first"), make_agent(second, name="second")]
        async with running_app(database, *agents, planner=two_greetings) as app:
            user_id = await app.create_creator()
            bystander = await app.executor.start(user_id, REQUEST)
            calls.clear()
            await app.execute(
                "UPDATE agent_runs SET status = 'running',"
                " lease_expires_at = now() + interval '1 hour' WHERE id = :id",
                id=bystander.workflow_id,
            )
            is_broken = True
            # A shutdown cancels what is running.
            running = asyncio.create_task(app.executor.start(user_id, REQUEST))
            await is_working.wait()
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
            found = await app.execute(
                "SELECT id FROM agent_runs WHERE agent_name = 'workflow'"
                " AND status = 'running' AND id != :id",
                id=bystander.workflow_id,
            )
            workflow_id = found.scalar_one()

            is_broken = False
            result = await app.executor.resume(user_id, workflow_id)
            assert result.status == RunStatus.SUCCEEDED
            statuses = [run.status for run in await app.attempts(workflow_id)]
            assert statuses == [
                RunStatus.SUCCEEDED,
                RunStatus.CANCELLED,
                RunStatus.SUCCEEDED,
            ]
            # Its worker may still be alive.
            with pytest.raises(WorkflowConflictError):
                await app.executor.resume(user_id, bystander.workflow_id)
            other = await app.executor.get(user_id, bystander.workflow_id)
            assert other.status == RunStatus.RUNNING

    asyncio.run(main())
    assert calls == ["first", "second", "second"]


def test_attempts_are_recorded_with_model_and_cost(database: Settings) -> None:
    async def call_model(task: AgentTask, context: AgentContext) -> AgentResult:
        response = LLMResponse(
            text="Hi",
            provider="ollama",
            model="exact-model",
            usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
            duration_ms=1,
            finish_reason=None,
            request_id="1",
            provider_request_id=None,
            estimated_cost_usd=Decimal("0.25"),
        )
        context.record_llm_call("Greet", response)
        return AgentResult(output={"text": "Hi"})

    async def main() -> None:
        async with running_app(database, make_agent(call_model)) as app:
            user_id = await app.create_creator()
            result = await app.executor.start(user_id, REQUEST)
            [run] = await app.attempts(result.workflow_id)
            assert run.agent_name == "greeter"
            assert run.status == RunStatus.SUCCEEDED
            assert run.output == {"text": "Hi"}
            assert (run.model_version, run.prompt) == ("exact-model", "Greet")
            assert (run.input_tokens, run.output_tokens) == (10, 5)
            assert run.cost_usd == Decimal("0.25")
            assert run.finished_at >= run.started_at

    asyncio.run(main())


def test_workflows_of_other_creators_do_not_exist(database: Settings) -> None:
    async def main() -> None:
        async with running_app(database, make_agent(requires_approval=True)) as app:
            owner, stranger = await app.create_creator(), await app.create_creator()
            workflow_id = (await app.executor.start(owner, REQUEST)).workflow_id
            calls: list[Callable[[], Awaitable[Any]]] = [
                lambda: app.executor.get(stranger, workflow_id),
                lambda: app.executor.history(stranger, workflow_id),
                lambda: app.executor.resume(stranger, workflow_id, ANY_DECISION),
                lambda: app.executor.get(stranger, uuid.uuid4()),
            ]
            for call in calls:
                with pytest.raises(WorkflowNotFoundError):
                    await call()
            waiting = await app.executor.get(owner, workflow_id)
            assert waiting.status == RunStatus.AWAITING_APPROVAL

    asyncio.run(main())


def test_deleting_a_profile_deletes_its_states_only(database: Settings) -> None:
    async def main() -> None:
        async with running_app(database, make_agent()) as app:
            leaver, other = await app.create_creator(), await app.create_creator()
            deleted = await app.executor.start(leaver, REQUEST)
            kept = await app.executor.start(other, REQUEST)
            assert await app.count_states(deleted.workflow_id) > 0

            async with app.infrastructure.session_factory() as session:
                assert await profiles.delete_profile(session, leaver)

            assert await app.count_states(deleted.workflow_id) == 0
            assert await app.count_states(kept.workflow_id) > 0

    asyncio.run(main())


def test_deleting_a_profile_during_a_workflow_leaves_nothing(database: Settings) -> None:
    async def delete_owner(task: AgentTask, context: AgentContext) -> AgentResult:
        async with context.services.session_factory() as session:
            assert await profiles.delete_profile(session, context.user_id)
        workflow_ids.append(context.workflow_id)
        return AgentResult(output={"text": "private"})

    workflow_ids: list[UUID] = []

    async def main() -> None:
        async with running_app(database, make_agent(delete_owner)) as app:
            user_id = await app.create_creator()
            with pytest.raises(WorkflowNotFoundError):
                await app.executor.start(user_id, REQUEST)
            assert await app.count_states(workflow_ids[0]) == 0

    asyncio.run(main())


def test_no_database_connection_is_kept_while_an_agent_works(database: Settings) -> None:
    in_use = []

    async def main() -> None:
        async def look(task: AgentTask, context: AgentContext) -> AgentResult:
            in_use.append(app.infrastructure.engine.pool.checkedout())
            return AgentResult(output={})

        async with running_app(database, make_agent(look)) as app:
            await app.executor.start(await app.create_creator(), REQUEST)

    asyncio.run(main())
    assert in_use == [0]


def test_a_storage_failure_can_be_resumed(database: Settings) -> None:
    async def main() -> None:
        async with running_app(database, make_agent()) as app:
            user_id = await app.create_creator()
            await app.execute("ALTER TABLE langgraph.checkpoints RENAME TO away")
            try:
                with pytest.raises(WorkflowUnavailableError):
                    await app.executor.start(user_id, REQUEST)
            finally:
                await app.execute("ALTER TABLE langgraph.away RENAME TO checkpoints")
            found = await app.execute(
                "SELECT r.id FROM agent_runs r JOIN creator_profiles p"
                " ON p.id = r.creator_profile_id WHERE p.user_id = :id",
                id=user_id,
            )
            workflow_id = found.scalar_one()
            # The lease was given back, so there is no need to wait.
            result = await app.executor.resume(user_id, workflow_id)
            assert result.status == RunStatus.SUCCEEDED

    asyncio.run(main())


def test_the_application_can_run_workflows(api: TestClient) -> None:
    """With the executor, registry, and checkpointer that startup creates."""
    state = main.app.state

    async def use() -> None:
        async with state.infrastructure.session_factory() as session:
            user = User(email=f"{uuid.uuid4().hex}@example.com")
            session.add(CreatorProfile(user=user, name="Creator"))
            await session.commit()
        request = WorkflowRequest(user_request="Hello", task_type="echo")
        result = await state.workflows.start(user.id, request)
        assert result.final_result == {"echo": "Hello"}

    api.portal.call(use)
