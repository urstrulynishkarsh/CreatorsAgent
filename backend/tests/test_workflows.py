"""Tests of the workflow graph, with states and runs kept in memory."""

import asyncio
import json
import logging
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langsmith import utils as langsmith_utils

from app.agents import executor as executor_module
from app.agents import nodes
from app.agents.base.base_agent import AgentContext, AgentResult, AgentTask, BaseAgent
from app.agents.exceptions import (
    AgentError,
    AgentInputError,
    AgentOutputError,
    AgentTemporaryError,
    ProfileRequiredError,
    WorkflowConflictError,
    WorkflowNotFoundError,
)
from app.agents.executor import WorkflowExecutor
from app.agents.orchestration.checkpoint import create_serializer
from app.agents.orchestration.planning import PlannedTask
from app.agents.state import WorkflowState
from app.llm.exceptions import LLMUnavailableError
from app.models.enums import RunStatus
from app.schemas.workflows import WorkflowRequest, WorkflowResult
from tests.workflows import (
    NO_SERVICES,
    REQUEST,
    FakeRunStore,
    decide,
    make_agent,
    make_registry,
)

PRIVATE = "a private detail of the creator"


@pytest.fixture(autouse=True)
def no_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nodes, "RETRY_DELAY_SECONDS", 0)


@pytest.fixture
def runs() -> FakeRunStore:
    return FakeRunStore()


def create(runs: FakeRunStore, *agents: BaseAgent, **options: Any) -> WorkflowExecutor:
    return WorkflowExecutor(
        make_registry(*agents),
        NO_SERVICES,
        InMemorySaver(serde=create_serializer()),
        runs=runs,
        **options,
    )


def start(
    runs: FakeRunStore, *agents: BaseAgent, request: WorkflowRequest = REQUEST, **options: Any
) -> WorkflowResult:
    return asyncio.run(create(runs, *agents, **options).start(runs.user_id, request))


def plan(*tasks: PlannedTask) -> Any:
    async def planner(state: WorkflowState) -> list[PlannedTask]:
        return list(tasks)

    return planner


def test_a_request_is_planned_executed_and_answered(runs: FakeRunStore) -> None:
    result = start(runs, make_agent())

    assert result.status == RunStatus.SUCCEEDED
    assert result.final_result == {"text": "Hello"}
    assert result.errors == []
    assert runs.workflows[result.workflow_id].status == RunStatus.SUCCEEDED
    assert [event.event_type for event in runs.events] == [
        "plan",
        "select_agent",
        "run_agent",
        "finish",
    ]
    assert runs.attempts[0]["agent_name"] == "greeter"


def test_later_steps_see_the_results_of_earlier_ones(runs: FakeRunStore) -> None:
    seen: list[AgentTask] = []

    async def remember(task: AgentTask, context: AgentContext) -> AgentResult:
        seen.append(task)
        return AgentResult(output={"step": len(seen)}, message=f"Step {len(seen)}")

    planner = plan(PlannedTask("greet"), PlannedTask("greet"), PlannedTask("greet"))
    result = start(runs, make_agent(remember), planner=planner)

    assert seen[2].previous_results == [{"step": 1}, {"step": 2}]
    assert [message["content"] for message in seen[2].messages] == [
        "Say hello",
        "Step 1",
        "Step 2",
    ]
    assert result.intermediate_results == [{"step": 1}, {"step": 2}, {"step": 3}]
    assert result.final_result == {"step": 3}


def test_two_different_agents_run_one_after_the_other(runs: FakeRunStore) -> None:
    """A plan with two steps, of which the second works with the result of the first."""
    order: list[str] = []

    async def research(task: AgentTask, context: AgentContext) -> AgentResult:
        order.append("research starts")
        assert task.previous_results == []
        await asyncio.sleep(0.01)  # Would let a parallel step overtake it.
        order.append("research ends")
        return AgentResult(output={"facts": ["red", "green"]})

    async def write(task: AgentTask, context: AgentContext) -> AgentResult:
        order.append("write")
        [research_result] = task.previous_results
        return AgentResult(output={"text": " and ".join(research_result["facts"])})

    result = start(
        runs,
        make_agent(write, name="writer", task_types=frozenset({"write"})),
        make_agent(research, name="researcher", task_types=frozenset({"research"})),
        planner=plan(PlannedTask("research"), PlannedTask("write")),
    )

    assert order == ["research starts", "research ends", "write"]
    assert result.status == RunStatus.SUCCEEDED
    assert result.intermediate_results == [
        {"facts": ["red", "green"]},
        {"text": "red and green"},
    ]
    assert result.final_result == {"text": "red and green"}
    assert [run["agent_name"] for run in runs.attempts] == ["researcher", "writer"]


def test_an_agent_can_be_chosen_by_name(runs: FakeRunStore) -> None:
    request = REQUEST.model_copy(update={"agent_name": "second"})
    start(runs, make_agent(name="first"), make_agent(name="second"), request=request)

    assert [attempt["agent_name"] for attempt in runs.attempts] == ["second"]


@pytest.mark.parametrize(
    ("options", "code"),
    [
        ({"request": WorkflowRequest(user_request="x", task_type="y")}, "AgentNotFoundError"),
        ({"planner": plan()}, "PlanError"),
        ({"planner": plan(*[PlannedTask("greet")] * 21)}, "PlanError"),
        # The whole plan is checked first, so that nothing is done in vain.
        ({"planner": plan(PlannedTask("greet"), PlannedTask("y"))}, "AgentNotFoundError"),
    ],
)
def test_without_a_valid_plan_no_agent_runs(
    runs: FakeRunStore, options: dict[str, Any], code: str
) -> None:
    result = start(runs, make_agent(), **options)

    assert result.status == RunStatus.FAILED
    assert [error.code for error in result.errors] == [code]
    assert runs.attempts == []


def test_temporary_errors_are_retried(runs: FakeRunStore) -> None:
    contexts: list[AgentContext] = []

    async def fail_twice(task: AgentTask, context: AgentContext) -> AgentResult:
        contexts.append(context)
        if len(contexts) < 3:
            raise AgentTemporaryError
        return AgentResult(output={"ok": True})

    result = start(runs, make_agent(fail_twice))

    assert result.status == RunStatus.SUCCEEDED
    assert len(result.errors) == 2
    assert [attempt["attempt"] for attempt in runs.attempts] == [1, 2, 3]
    assert len({context.task_id for context in contexts}) == 1
    assert len({context.run_id for context in contexts}) == 3


def test_retries_are_counted_for_each_step(runs: FakeRunStore) -> None:
    calls = 0

    async def fail_every_other_time(task: AgentTask, context: AgentContext) -> AgentResult:
        nonlocal calls
        calls += 1
        if calls % 2:
            raise AgentTemporaryError
        return AgentResult(output={})

    planner = plan(PlannedTask("greet"), PlannedTask("greet"))
    result = start(runs, make_agent(fail_every_other_time, max_retries=1), planner=planner)

    assert result.status == RunStatus.SUCCEEDED
    assert calls == 4


def test_the_longest_possible_workflow_fits_the_recursion_limit(runs: FakeRunStore) -> None:
    calls = 0

    async def fail_five_times(task: AgentTask, context: AgentContext) -> AgentResult:
        nonlocal calls
        calls += 1
        if calls % 6:
            raise AgentTemporaryError
        return AgentResult(output={})

    planner = plan(*[PlannedTask("greet")] * 20)
    result = start(runs, make_agent(fail_five_times, max_retries=5), planner=planner)

    assert result.status == RunStatus.SUCCEEDED
    assert calls == 120


@pytest.mark.parametrize(
    ("error", "attempts", "message"),
    [
        (AgentTemporaryError(), 3, AgentTemporaryError.message),
        (AgentError("Too long."), 1, "Too long."),
        # LLMService has already retried it.
        (LLMUnavailableError(), 1, LLMUnavailableError.message),
        (RuntimeError(PRIVATE), 1, AgentError.message),
    ],
)
def test_lasting_errors_end_the_workflow(
    runs: FakeRunStore,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    attempts: int,
    message: str,
) -> None:
    async def fail(task: AgentTask, context: AgentContext) -> AgentResult:
        raise error

    with caplog.at_level(logging.DEBUG):
        result = start(runs, make_agent(fail))

    assert result.status == RunStatus.FAILED
    assert result.final_result is None
    assert len(runs.attempts) == attempts
    assert result.errors[-1].message == message
    assert runs.workflows[result.workflow_id].error == message
    # Our own classes have a meaning for clients, but others only for the log.
    is_known = not isinstance(error, RuntimeError)
    assert result.errors[-1].code == (type(error).__name__ if is_known else "AgentError")
    logged = " ".join(str(vars(record)) for record in caplog.records)
    assert type(error).__name__ in logged
    assert PRIVATE not in logged


def test_a_slow_agent_is_stopped_and_not_repeated(runs: FakeRunStore) -> None:
    async def sleep(task: AgentTask, context: AgentContext) -> AgentResult:
        await asyncio.sleep(60)
        raise AssertionError

    result = start(runs, make_agent(sleep, timeout_seconds=0.01))

    assert [error.code for error in result.errors] == ["AgentTimeoutError"]
    assert len(runs.attempts) == 1


def test_a_cancellation_within_an_agent_is_its_failure(runs: FakeRunStore) -> None:
    async def cancel(task: AgentTask, context: AgentContext) -> AgentResult:
        raise asyncio.CancelledError

    result = start(runs, make_agent(cancel))

    assert result.status == RunStatus.FAILED
    assert runs.attempts[0]["error"] == AgentError.message


@pytest.mark.parametrize(
    "result", [None, {"text": "x"}, AgentResult({"password": "x"}), AgentResult({"x": object()})]
)
def test_unusable_results_are_refused(runs: FakeRunStore, result: Any) -> None:
    async def answer(task: AgentTask, context: AgentContext) -> AgentResult:
        return result

    outcome = start(runs, make_agent(answer))

    assert [error.code for error in outcome.errors] == ["AgentOutputError"]
    assert outcome.intermediate_results == []


def test_an_agent_can_check_its_input_and_output(runs: FakeRunStore) -> None:
    def refuse(error: Exception) -> Any:
        def check(self: BaseAgent, _: object) -> None:
            raise error

        return check

    refuses_input = make_agent(validate_input=refuse(AgentInputError("No topic.")))
    refuses_output = make_agent(validate_output=refuse(AgentOutputError("Too short.")))

    assert start(runs, refuses_input).errors[0].message == "No topic."
    assert start(runs, refuses_output).errors[0].message == "Too short."


def test_model_calls_of_a_failed_attempt_are_recorded(runs: FakeRunStore) -> None:
    async def fail(task: AgentTask, context: AgentContext) -> AgentResult:
        context.record_llm_call("prompt", "response")
        raise AgentError

    start(runs, make_agent(fail))

    assert runs.attempts[0]["llm_calls"] == [("prompt", "response")]


def test_an_approved_agent_runs_and_can_read_the_comment(runs: FakeRunStore) -> None:
    tasks: list[AgentTask] = []

    async def remember(task: AgentTask, context: AgentContext) -> AgentResult:
        tasks.append(task)
        return AgentResult(output={"done": True})

    planner = plan(PlannedTask("greet", "draft"), PlannedTask("greet", "send"))
    executor = create(
        runs,
        make_agent(name="draft"),
        make_agent(remember, name="send", requires_approval=True),
        planner=planner,
    )

    async def main() -> None:
        paused = await executor.start(runs.user_id, REQUEST)
        assert paused.status == RunStatus.AWAITING_APPROVAL
        assert paused.approval_request.agent_name == "send"
        assert paused.approval_request.previous_results == [{"text": "Hello"}]
        assert tasks == []
        assert await executor.get(runs.user_id, paused.workflow_id) == paused

        decision = decide(paused, comment="Be brief")
        done = await executor.resume(runs.user_id, paused.workflow_id, decision)
        assert done.status == RunStatus.SUCCEEDED
        assert done.approval_request is None
        assert tasks[0].messages[-1] == {"role": "user", "content": "Be brief"}

        with pytest.raises(WorkflowConflictError):
            await executor.resume(runs.user_id, paused.workflow_id, decision)
        assert len(tasks) == 1

    asyncio.run(main())
    assert [event.event_type for event in runs.events].count("approval_requested") == 1


def test_a_rejected_agent_never_runs(runs: FakeRunStore) -> None:
    executor = create(runs, make_agent(requires_approval=True))

    async def main() -> WorkflowResult:
        paused = await executor.start(runs.user_id, REQUEST)
        with pytest.raises(WorkflowConflictError, match="waiting"):
            await executor.resume(runs.user_id, paused.workflow_id)
        decision = decide(paused, approved=False)
        return await executor.resume(runs.user_id, paused.workflow_id, decision)

    result = asyncio.run(main())
    assert result.status == RunStatus.CANCELLED
    assert result.final_result is None
    assert runs.attempts == []


def test_a_retry_does_not_ask_again(runs: FakeRunStore) -> None:
    calls = 0

    async def fail_once(task: AgentTask, context: AgentContext) -> AgentResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise AgentTemporaryError
        return AgentResult(output={})

    executor = create(runs, make_agent(fail_once, requires_approval=True))

    async def main() -> WorkflowResult:
        paused = await executor.start(runs.user_id, REQUEST)
        return await executor.resume(
            runs.user_id, paused.workflow_id, decide(paused)
        )

    assert asyncio.run(main()).status == RunStatus.SUCCEEDED
    assert calls == 2


def test_other_users_cannot_reach_a_workflow(runs: FakeRunStore) -> None:
    executor = create(runs, make_agent(requires_approval=True))
    stranger = uuid.uuid4()

    async def main() -> None:
        with pytest.raises(ProfileRequiredError):
            await executor.start(stranger, REQUEST)
        paused = await executor.start(runs.user_id, REQUEST)
        for call in (
            executor.get(stranger, paused.workflow_id),
            executor.history(stranger, paused.workflow_id),
            executor.resume(stranger, paused.workflow_id, decide(paused)),
        ):
            with pytest.raises(WorkflowNotFoundError):
                await call

    asyncio.run(main())
    assert runs.attempts == []


def test_a_deleted_workflow_leaves_no_state_behind(runs: FakeRunStore) -> None:
    async def delete(task: AgentTask, context: AgentContext) -> AgentResult:
        del runs.workflows[context.workflow_id]
        return AgentResult(output={"text": PRIVATE})

    saver = InMemorySaver(serde=create_serializer())
    executor = WorkflowExecutor(
        make_registry(make_agent(delete)), NO_SERVICES, saver, runs=runs
    )

    with pytest.raises(WorkflowNotFoundError):
        asyncio.run(executor.start(runs.user_id, REQUEST))
    assert list(saver.list(None)) == []


def test_a_mistake_in_the_graph_marks_the_workflow_as_failed(
    runs: FakeRunStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: object, **__: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(runs, "start_attempt", broken)

    with pytest.raises(RuntimeError):
        start(runs, make_agent())
    assert [run.status for run in runs.workflows.values()] == [RunStatus.FAILED]


def test_the_state_is_plain_json_and_has_no_services(runs: FakeRunStore) -> None:
    executor = create(runs, make_agent(requires_approval=True))
    result = asyncio.run(executor.start(runs.user_id, REQUEST))
    config = {"configurable": {"thread_id": str(result.workflow_id)}}
    state = asyncio.run(executor._graph.aget_state(config)).values

    assert set(state) == set(WorkflowState.__annotations__)
    assert json.loads(json.dumps(state)) == state
    # A StrEnum also passes as JSON, but would be saved as a Python object.
    assert type(state["execution_status"]) is str
    assert type(state["approval_status"]) is str


def test_loading_a_state_cannot_run_code() -> None:
    serializer = create_serializer()
    saved = serializer.dumps_typed(WorkflowRequest(user_request="x", task_type="y"))

    assert not isinstance(serializer.loads_typed(saved), WorkflowRequest)


def test_nothing_is_sent_to_langsmith(
    runs: FakeRunStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    langsmith_utils.get_env_var.cache_clear()
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    enabled = []

    async def look(task: AgentTask, context: AgentContext) -> AgentResult:
        enabled.append(langsmith_utils.tracing_is_enabled())
        return AgentResult(output={})

    try:
        assert langsmith_utils.tracing_is_enabled()
        start(runs, make_agent(look))
    finally:
        langsmith_utils.get_env_var.cache_clear()
    assert enabled == [False]


def test_a_late_decision_does_not_answer_the_next_request(runs: FakeRunStore) -> None:
    """For example a double click, when both steps need approval."""
    calls: list[str] = []

    def agent(name: str) -> BaseAgent:
        async def note(task: AgentTask, context: AgentContext) -> AgentResult:
            calls.append(name)
            return AgentResult(output={})

        return make_agent(note, name=name, requires_approval=True)

    planner = plan(PlannedTask("greet", "first"), PlannedTask("greet", "second"))
    executor = create(runs, agent("first"), agent("second"), planner=planner)

    async def main() -> None:
        paused = await executor.start(runs.user_id, REQUEST)
        click = decide(paused)
        paused_again = await executor.resume(runs.user_id, paused.workflow_id, click)
        assert paused_again.status == RunStatus.AWAITING_APPROVAL

        with pytest.raises(WorkflowConflictError, match="current approval request"):
            await executor.resume(runs.user_id, paused.workflow_id, click)
        assert calls == ["first"]

        decision = decide(paused_again)
        done = await executor.resume(runs.user_id, paused.workflow_id, decision)
        assert done.status == RunStatus.SUCCEEDED

    asyncio.run(main())
    assert calls == ["first", "second"]


def test_a_workflow_can_be_read_before_its_first_step() -> None:
    """LangGraph's first checkpoint has only the fields that nodes add to."""
    first = SimpleNamespace(
        values={"messages": [], "errors": [], "intermediate_results": {}}, interrupts=()
    )
    result = executor_module._result(uuid.uuid4(), RunStatus.RUNNING, None, first)
    assert result.status == RunStatus.RUNNING
    assert result.intermediate_results == []
