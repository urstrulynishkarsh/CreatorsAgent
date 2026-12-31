"""The steps of the workflow graph. Each returns only the changes to the state."""

import asyncio
import logging
import traceback
from typing import Any
from uuid import UUID, uuid4

from langgraph.runtime import Runtime

from app.agents.base.base_agent import (
    AgentContext,
    AgentResult,
    AgentServices,
    AgentTask,
    BaseAgent,
)
from app.agents.exceptions import (
    AgentError,
    AgentInterruptedError,
    AgentOutputError,
    AgentTimeoutError,
    PlanError,
)
from app.agents.orchestration.planning import MAX_PLAN_STEPS, Planner
from app.agents.registry import AgentRegistry
from app.agents.state import (
    PlanStep,
    StepError,
    WorkflowState,
    check_output,
    current_step,
    next_step,
    now,
    results_in_order,
)
from app.llm.exceptions import LLMError
from app.models.enums import ApprovalStatus, RunStatus
from app.services.agent_runs import AgentRunStore, EarlierAttempts, Lease

logger = logging.getLogger(__name__)

# Doubles with every retry.
RETRY_DELAY_SECONDS = 1.0


class WorkflowNodes:
    def __init__(
        self,
        registry: AgentRegistry,
        services: AgentServices,
        runs: AgentRunStore,
        planner: Planner,
    ) -> None:
        self._registry = registry
        self._services = services
        self._runs = runs
        self._planner = planner

    async def plan(self, state: WorkflowState) -> dict[str, Any]:
        """Choose the tasks and their agents, before any of them runs."""
        try:
            tasks = await self._planner(state)
            if not 1 <= len(tasks) <= MAX_PLAN_STEPS:
                raise PlanError
            steps = [
                PlanStep(
                    task_id=str(uuid4()),
                    task_type=task.task_type,
                    agent_name=self._registry.select(
                        task.task_type, task.agent_name
                    ).agent_name,
                )
                for task in tasks
            ]
        except Exception as error:
            return _fail(state, error)
        return {"execution_plan": steps, "updated_at": now()}

    async def select_agent(self, state: WorkflowState) -> dict[str, Any]:
        """Move on to the next step of the plan."""
        step = next_step(state)
        try:
            # It can be gone if the workflow was resumed by a newer version.
            agent = self._registry.get(step["agent_name"])
        except AgentError as error:
            return _fail(state, error)
        needs_approval = agent.requires_approval
        status = RunStatus.AWAITING_APPROVAL if needs_approval else RunStatus.RUNNING
        return {
            "task_id": step["task_id"],
            "current_agent": agent.agent_name,
            "retry_count": 0,
            "known_interruptions": 0,
            "requires_human_approval": needs_approval,
            "approval_status": ApprovalStatus.PENDING.value if needs_approval else None,
            "execution_status": status.value,
            "updated_at": now(),
        }

    async def run_agent(
        self, state: WorkflowState, runtime: Runtime[Lease]
    ) -> dict[str, Any]:
        """Run the agent once. Its failures become part of the state."""
        lease = runtime.context
        step = current_step(state)
        task_id = UUID(step["task_id"])
        # From the database and not the state, which does not know of attempts that
        # were cut off.
        earlier = await self._runs.get_earlier_attempts(lease, task_id)
        if earlier.succeeded is not None:
            run = earlier.succeeded
            return _success(step, run.output, run.config.get("message"))
        try:
            agent = self._registry.get(step["agent_name"])
            if earlier.total > agent.max_retries:
                raise AgentInterruptedError
        except AgentError as error:
            return {"errors": [_describe(state, error)], "updated_at": now()}
        if _must_ask_again(agent, state, earlier):
            return {
                "known_interruptions": earlier.interrupted,
                "approval_status": ApprovalStatus.PENDING.value,
                "execution_status": RunStatus.AWAITING_APPROVAL.value,
                "updated_at": now(),
            }

        run_id = await self._runs.start_attempt(
            lease,
            profile_id=UUID(state["creator_profile_id"]),
            agent_name=step["agent_name"],
            task_type=step["task_type"],
            task_id=task_id,
            attempt=earlier.total + 1,
        )
        context = AgentContext(
            user_id=UUID(state["user_id"]),
            creator_profile_id=UUID(state["creator_profile_id"]),
            workflow_id=lease.workflow_id,
            task_id=task_id,
            run_id=run_id,
            services=self._services,
        )
        try:
            result = await _execute(agent, _task(state, step), context)
        except Exception as error:
            failure = _describe(state, error)
            await self._runs.finish_attempt(
                lease, run_id, context.llm_calls, error=failure["message"]
            )
            return {
                "errors": [failure],
                "retry_count": earlier.total,
                "updated_at": now(),
            }
        await self._runs.finish_attempt(
            lease,
            run_id,
            context.llm_calls,
            output=result.output,
            message=result.message,
        )
        return _success(step, result.output, result.message)

    async def handle_error(self, state: WorkflowState) -> dict[str, Any]:
        """Prepare another attempt after a temporary error, or give up."""
        attempts = state["retry_count"]
        if (
            state["errors"][-1]["retryable"]
            and attempts < self._registry.get(state["current_agent"]).max_retries
        ):
            await asyncio.sleep(RETRY_DELAY_SECONDS * 2**attempts)
            return {"retry_count": attempts + 1, "updated_at": now()}
        return {"execution_status": RunStatus.FAILED.value, "updated_at": now()}

    async def finish(self, state: WorkflowState) -> dict[str, Any]:
        """Every workflow ends here, also one that failed or was rejected."""
        if state["execution_status"] != RunStatus.RUNNING:
            return {"updated_at": now()}
        last = state["execution_plan"][-1]["task_id"]
        return {
            "final_result": state["intermediate_results"][last],
            "execution_status": RunStatus.SUCCEEDED.value,
            "updated_at": now(),
        }


def _must_ask_again(
    agent: BaseAgent, state: WorkflowState, earlier: EarlierAttempts
) -> bool:
    """Whether the agent may have acted outside this application before it was cut off.

    Nobody can tell from here, so the creator has to decide about another attempt.
    """
    return agent.requires_approval and (
        earlier.interrupted > state["known_interruptions"]
    )


def _success(
    step: PlanStep, output: dict[str, Any], message: str | None
) -> dict[str, Any]:
    changes: dict[str, Any] = {
        "intermediate_results": {step["task_id"]: output},
        "updated_at": now(),
    }
    if message:
        changes["messages"] = [{"role": "assistant", "content": message}]
    return changes


def _task(state: WorkflowState, step: PlanStep) -> AgentTask:
    asset_id = state.get("asset_id")
    return AgentTask(
        task_type=step["task_type"],
        user_request=state["user_request"],
        messages=state["messages"],
        previous_results=results_in_order(state),
        asset_id=None if asset_id is None else UUID(asset_id),
    )


async def _execute(
    agent: BaseAgent, task: AgentTask, context: AgentContext
) -> AgentResult:
    agent.validate_input(task)
    try:
        async with asyncio.timeout(agent.timeout_seconds) as limit:
            result = await agent.execute(task, context)
    except TimeoutError:
        if limit.expired():
            raise AgentTimeoutError from None
        raise  # A time limit within the agent.
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            raise  # The application is shutting down. The workflow can be resumed.
        raise AgentError from None  # Only something within the agent was cancelled.
    try:
        check_output(result.output)
        check_output({"message": result.message})
    except (AttributeError, TypeError, ValueError):
        raise AgentOutputError from None
    agent.validate_output(result)
    return result


def _describe(state: WorkflowState, error: Exception) -> StepError:
    """Turn an exception into something that is safe to store and show."""
    if isinstance(error, LLMError):
        # LLMService has already repeated the request if that made sense.
        code, message, retryable = type(error).__name__, error.message, False
    elif isinstance(error, AgentError):
        code, message = type(error).__name__, error.message
        retryable = error.retryable
    else:
        # Which exception it was concerns only us. It is in the log.
        code, message, retryable = AgentError.__name__, AgentError.message, False
    # Without the exception's own text, which can quote a prompt or an answer.
    logger.warning(
        "Workflow step failed",
        extra={
            "workflow_id": state["workflow_id"],
            "task_id": state["task_id"],
            "agent_name": state["current_agent"],
            "retryable": retryable,
        }
        | error_details(error),
    )
    return StepError(
        task_id=state["task_id"],
        agent_name=state["current_agent"],
        code=code,
        message=message,
        retryable=retryable,
    )


def _fail(state: WorkflowState, error: Exception) -> dict[str, Any]:
    return {
        "errors": [_describe(state, error)],
        "execution_status": RunStatus.FAILED.value,
        "updated_at": now(),
    }


def error_details(error: BaseException) -> dict[str, Any]:
    """Where an exception happened, for the log, but not what it says."""
    return {
        "error": type(error).__name__,
        "traceback": traceback.format_tb(error.__traceback__),
    }
