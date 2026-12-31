"""What happens to workflows when workers crash, stall, or compete.

Each App stands for a worker with its own connections. Skipped unless
RUN_POSTGRES_TESTS=1.
"""

import asyncio
import signal
import subprocess
import sys
import time
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.exc import OperationalError

from app.agents import executor as executor_module
from app.agents.base.base_agent import AgentContext, AgentResult, AgentTask, BaseAgent
from app.agents.exceptions import WorkflowConflictError, WorkflowUnavailableError
from app.agents.orchestration.planning import PlannedTask
from app.agents.state import WorkflowState
from app.config import Settings
from app.models.enums import RunStatus
from app.schemas.workflows import WorkflowResult
from app.services import agent_runs
from tests.postgres import needs_postgres
from tests.workflow_app import App, running_app
from tests.workflows import REQUEST, decide, make_agent

pytestmark = needs_postgres


class Work:
    """What an agent does: it reports its start and can be held up."""

    def __init__(self, **output: Any) -> None:
        self.output = output
        self.starts = 0
        self.was_stopped = False
        self.started = asyncio.Event()
        self.may_finish = asyncio.Event()

    async def __call__(self, task: AgentTask, context: AgentContext) -> AgentResult:
        self.starts += 1
        self.started.set()
        try:
            await self.may_finish.wait()
        except asyncio.CancelledError:
            self.was_stopped = True
            raise
        return AgentResult(output=self.output)


async def at_once(task: AgentTask, context: AgentContext) -> AgentResult:
    return AgentResult(output={"by": "the other worker"})


async def only_workflow(app: App, user_id: UUID) -> UUID:
    found = await app.execute(
        "SELECT r.id FROM agent_runs r JOIN creator_profiles p"
        " ON p.id = r.creator_profile_id"
        " WHERE p.user_id = :id AND r.agent_name = 'workflow'",
        id=user_id,
    )
    return found.scalar_one()


async def wait_until_done(app: App, user_id: UUID, workflow_id: UUID) -> WorkflowResult:
    async with asyncio.timeout(10):
        while True:
            result = await app.executor.get(user_id, workflow_id)
            if result.status != RunStatus.RUNNING:
                return result
            await asyncio.sleep(0.02)


async def interrupt(app: App, agent_work: Work, call: Any) -> None:
    """Shut down a worker while the agent runs."""
    running = asyncio.create_task(call)
    await agent_work.started.wait()
    agent_work.started.clear()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running


@pytest.fixture(autouse=True)
def no_other_lost_workflows(database: Settings) -> None:
    """The tests share a database, and recovery takes whatever it finds."""

    async def clean() -> None:
        async with running_app(database) as app:
            await app.execute("DELETE FROM agent_runs")

    asyncio.run(clean())


def test_a_killed_process_is_replaced(database: Settings) -> None:
    worker = subprocess.Popen(
        [sys.executable, "-m", "tests.crashing_worker"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        user_id = UUID(worker.stdout.readline().strip())
        assert worker.stdout.readline() == "first\n"
        workflow_id = UUID(worker.stdout.readline().split()[1])
    finally:
        worker.send_signal(signal.SIGKILL)
        worker.wait()
    calls: list[str] = []

    def agent(name: str) -> BaseAgent:
        async def note(task: AgentTask, context: AgentContext) -> AgentResult:
            calls.append(name)
            return AgentResult(output={"after": task.previous_results})

        return make_agent(note, name=name)

    async def main() -> None:
        async with running_app(database, agent("first"), agent("second")) as app:
            # Nobody can know yet that it is gone.
            assert await app.executor.recover_lost() == 0
            await asyncio.sleep(2.1)
            assert await app.executor.recover_lost() == 1
            result = await wait_until_done(app, user_id, workflow_id)
            assert result.status == RunStatus.SUCCEEDED
            assert result.final_result == {"after": [{"from": "first"}]}
            runs = await app.attempts(workflow_id)
            assert [(run.agent_name, run.status) for run in runs] == [
                ("first", RunStatus.SUCCEEDED),
                ("second", RunStatus.CANCELLED),
                ("second", RunStatus.SUCCEEDED),
            ]
            assert [run.config["attempt"] for run in runs] == [1, 1, 2]

    asyncio.run(main())
    assert calls == ["second"]


def test_only_one_of_many_workers_takes_over(database: Settings) -> None:
    calls = 0

    async def count(task: AgentTask, context: AgentContext) -> AgentResult:
        nonlocal calls
        calls += 1
        return AgentResult(output={})

    async def main() -> None:
        work = Work()
        async with (
            running_app(database, make_agent(work)) as lost,
            running_app(database, make_agent(count)) as one,
            running_app(database, make_agent(count)) as two,
            running_app(database, make_agent(count)) as three,
        ):
            user_id = await lost.create_creator()
            await interrupt(lost, work, lost.executor.start(user_id, REQUEST))
            recovered = await asyncio.gather(
                *(app.executor.recover_lost() for app in (one, two, three) * 3)
            )
            assert sum(recovered) == 1
            workflow_id = await only_workflow(one, user_id)
            result = await wait_until_done(one, user_id, workflow_id)
            assert result.status == RunStatus.SUCCEEDED

    asyncio.run(main())
    assert calls == 1


def test_a_worker_that_wakes_up_too_late_changes_nothing(database: Settings) -> None:
    """Like a suspended machine: it does not even notice that its lease expired."""

    async def main() -> None:
        work = Work(by="the suspended worker")
        async with (
            running_app(database, make_agent(work)) as suspended,
            running_app(database, make_agent(at_once)) as other,
        ):
            user_id = await suspended.create_creator()
            running = asyncio.create_task(suspended.executor.start(user_id, REQUEST))
            await work.started.wait()
            workflow_id = await only_workflow(other, user_id)
            await other.lose_process(workflow_id)
            result = await other.executor.resume(user_id, workflow_id)
            history = await other.executor.history(user_id, workflow_id)

            work.may_finish.set()
            with pytest.raises(WorkflowConflictError):
                await running

            assert result.final_result == {"by": "the other worker"}
            assert await other.executor.get(user_id, workflow_id) == result
            assert await other.executor.history(user_id, workflow_id) == history
            runs = await other.attempts(workflow_id)
            assert [run.output for run in runs] == [None, {"by": "the other worker"}]

    asyncio.run(main())


def test_an_agent_is_stopped_when_the_lease_is_lost(
    database: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_runs, "RENEW_SECONDS", 0.05)

    async def main() -> None:
        work = Work()
        async with running_app(database, make_agent(work)) as app:
            user_id = await app.create_creator()
            running = asyncio.create_task(app.executor.start(user_id, REQUEST))
            await work.started.wait()
            await app.execute("UPDATE agent_runs SET lease_token = gen_random_uuid()")
            async with asyncio.timeout(5):
                with pytest.raises(WorkflowConflictError):
                    await running
            assert work.was_stopped

    asyncio.run(main())


def test_an_agent_is_stopped_before_a_lease_expires_that_cannot_be_renewed(
    database: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_runs, "LEASE_SECONDS", 1.0)
    monkeypatch.setattr(agent_runs, "RENEW_SECONDS", 0.1)

    async def unreachable(*_: object) -> None:
        raise OperationalError("UPDATE", {}, Exception())

    monkeypatch.setattr(agent_runs.AgentRunStore, "renew_lease", unreachable)

    async def main() -> None:
        work = Work()
        async with running_app(database, make_agent(work)) as app:
            user_id = await app.create_creator()
            began = time.monotonic()
            with pytest.raises(WorkflowConflictError):
                await app.executor.start(user_id, REQUEST)
            assert work.was_stopped
            assert time.monotonic() - began < 1.0

    asyncio.run(main())


def test_a_long_running_agent_keeps_its_lease(
    database: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_runs, "LEASE_SECONDS", 0.8)
    monkeypatch.setattr(agent_runs, "RENEW_SECONDS", 0.1)

    async def main() -> None:
        work = Work()
        async with (
            running_app(database, make_agent(work)) as app,
            running_app(database, make_agent(at_once)) as other,
        ):
            user_id = await app.create_creator()
            running = asyncio.create_task(app.executor.start(user_id, REQUEST))
            await work.started.wait()
            for _ in range(10):  # Twice as long as the lease.
                await asyncio.sleep(0.16)
                assert await other.executor.recover_lost() == 0
            work.may_finish.set()
            assert (await running).status == RunStatus.SUCCEEDED
            assert work.starts == 1

    asyncio.run(main())


def test_interruptions_count_towards_the_retry_limit(database: Settings) -> None:
    async def main() -> None:
        work = Work()
        async with running_app(database, make_agent(work, max_retries=1)) as app:
            user_id = await app.create_creator()
            await interrupt(app, work, app.executor.start(user_id, REQUEST))
            workflow_id = await only_workflow(app, user_id)
            await interrupt(app, work, app.executor.resume(user_id, workflow_id))

            result = await app.executor.resume(user_id, workflow_id)
            assert result.status == RunStatus.FAILED
            assert [error.code for error in result.errors] == ["AgentInterruptedError"]
            assert "part of its work" in result.error
            assert work.starts == 2

    asyncio.run(main())


@pytest.mark.parametrize("approved", [True, False])
def test_an_interrupted_agent_with_outside_effects_asks_again(
    database: Settings, approved: bool
) -> None:
    async def main() -> None:
        work = Work()
        agent = make_agent(work, requires_approval=True)
        async with running_app(database, agent) as app:
            user_id = await app.create_creator()
            first = await app.executor.start(user_id, REQUEST)
            assert first.approval_request.may_have_run is False
            workflow_id = first.workflow_id
            answer = app.executor.resume(user_id, workflow_id, decide(first))
            await interrupt(app, work, answer)

            again = await app.executor.resume(user_id, workflow_id)
            assert again.status == RunStatus.AWAITING_APPROVAL
            assert again.approval_request.may_have_run is True
            assert work.starts == 1
            # The first approval does not count for the second request.
            with pytest.raises(WorkflowConflictError):
                await app.executor.resume(user_id, workflow_id, decide(first))

            work.may_finish.set()
            result = await app.executor.resume(
                user_id, workflow_id, decide(again, approved)
            )
            expected = RunStatus.SUCCEEDED if approved else RunStatus.CANCELLED
            assert result.status == expected
            assert work.starts == (2 if approved else 1)

    asyncio.run(main())


def test_a_result_that_did_not_reach_the_state_is_used(
    database: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker is lost between finishing the agent and saving the checkpoint."""
    calls = 0

    async def answer(task: AgentTask, context: AgentContext) -> AgentResult:
        nonlocal calls
        calls += 1
        return AgentResult(output={"by": "the first run"}, message="Done")

    seen: list[AgentTask] = []

    async def look(task: AgentTask, context: AgentContext) -> AgentResult:
        seen.append(task)
        return AgentResult(output={})

    async def plan(state: WorkflowState) -> list[PlannedTask]:
        return [PlannedTask("greet", "answer"), PlannedTask("greet", "look")]

    finish = agent_runs.AgentRunStore.finish_attempt

    async def finish_and_fail(*args: Any, **values: Any) -> None:
        await finish(*args, **values)
        raise OperationalError("COMMIT", {}, Exception())

    async def main() -> None:
        agents = [
            make_agent(answer, name="answer", requires_approval=True),
            make_agent(look, name="look"),
        ]
        async with running_app(database, *agents, planner=plan) as app:
            user_id = await app.create_creator()
            paused = await app.executor.start(user_id, REQUEST)
            with monkeypatch.context() as patch:
                patch.setattr(agent_runs.AgentRunStore, "finish_attempt", finish_and_fail)
                with pytest.raises(WorkflowUnavailableError):
                    await app.executor.resume(user_id, paused.workflow_id, decide(paused))
            result = await app.executor.resume(user_id, paused.workflow_id)
            assert result.status == RunStatus.SUCCEEDED

    asyncio.run(main())
    assert calls == 1
    assert seen[0].previous_results == [{"by": "the first run"}]
    assert seen[0].messages[-1]["content"] == "Done"


def test_a_shutdown_hands_over_at_once(
    database: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(executor_module, "RECOVERY_SECONDS", 0.05)

    async def main() -> None:
        work = Work()
        async with running_app(database, make_agent(at_once)) as other:
            async with running_app(database, make_agent(work)) as app:
                user_id = await app.create_creator()
                submitted = await app.executor.submit(user_id, REQUEST)
                assert submitted.status == RunStatus.RUNNING
                await work.started.wait()
                # Leaving this block closes the executor, like a shutdown.
            assert work.was_stopped
            other.executor.start_recovery()
            result = await wait_until_done(other, user_id, submitted.workflow_id)
            assert result.final_result == {"by": "the other worker"}

    asyncio.run(main())


def test_waiting_and_finished_workflows_are_not_recovered(database: Settings) -> None:
    async def main() -> None:
        agents = [make_agent(at_once), make_agent(name="ask", requires_approval=True)]
        async with running_app(database, *agents) as app:
            user_id = await app.create_creator()
            await app.executor.start(user_id, REQUEST)
            asking = REQUEST.model_copy(update={"agent_name": "ask"})
            await app.executor.start(user_id, asking)
            assert await app.executor.recover_lost() == 0

    asyncio.run(main())
