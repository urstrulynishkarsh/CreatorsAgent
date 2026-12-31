"""Starts, resumes, and shows workflows. The way in for the rest of the application."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command, StateSnapshot
from langsmith import tracing_context
from sqlalchemy.exc import SQLAlchemyError

from app.agents.base.base_agent import AgentServices
from app.agents.exceptions import (
    AgentError,
    ProfileRequiredError,
    WorkflowConflictError,
    WorkflowNotFoundError,
    WorkflowUnavailableError,
)
from app.agents.graph import RECURSION_LIMIT, build_graph
from app.agents.nodes import WorkflowNodes, error_details
from app.agents.orchestration.human_approval import approval_request, resume_with
from app.agents.orchestration.planning import Planner, plan_single_task
from app.agents.registry import AgentRegistry
from app.agents.state import WorkflowState, initial_state, results_in_order
from app.models import AgentRun
from app.models.enums import RunStatus
from app.schemas.agents import AgentEventRead
from app.schemas.workflows import (
    ApprovalDecision,
    WorkflowErrorRead,
    WorkflowRequest,
    WorkflowResult,
)
from app.services import agent_runs
from app.services.agent_runs import AgentRunStore, Lease, LeaseLostError

logger = logging.getLogger(__name__)

STORAGE_ERRORS = (psycopg.Error, SQLAlchemyError)

# What an event repeats from the state. Never texts, which are in the state already.
EVENT_FIELDS = (
    "execution_status",
    "task_id",
    "current_agent",
    "retry_count",
    "approval_status",
)


# How often to look for workflows whose worker was lost.
RECOVERY_SECONDS = 30.0
# Bounds how much one worker takes over, for example after all others were restarted.
MAX_RECOVERED = 20
RELEASE_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class _Job:
    """A workflow that this worker has claimed, and how to continue it."""

    user_id: UUID
    lease: Lease
    input: WorkflowState | Command | None


class WorkflowExecutor:
    """Create one for the application's lifetime, and close it at the end.

    Always pass the id of the current user. A workflow of another creator is treated
    exactly like one that does not exist.

    `start` and `resume` return when the workflow ends or pauses. `submit` and
    `submit_decision` return at once, and the workflow runs in the background.
    """

    def __init__(
        self,
        registry: AgentRegistry,
        services: AgentServices,
        checkpointer: BaseCheckpointSaver,
        *,
        planner: Planner = plan_single_task,
        runs: AgentRunStore | None = None,
    ) -> None:
        self._runs = runs or AgentRunStore(services.session_factory)
        self._checkpointer = checkpointer
        nodes = WorkflowNodes(registry, services, self._runs, planner)
        self._graph = build_graph(nodes, self._runs, checkpointer)
        # asyncio keeps only weak references to tasks.
        self._running: set[asyncio.Task[None]] = set()
        self._recovery: asyncio.Task[None] | None = None

    async def start(self, user_id: UUID, request: WorkflowRequest) -> WorkflowResult:
        """Run a new workflow until it ends or needs approval.

        A failed agent is not an exception: see the result's status and errors.
        """
        return await self._run(await self._create(user_id, request))

    async def submit(self, user_id: UUID, request: WorkflowRequest) -> WorkflowResult:
        return self._run_in_background(await self._create(user_id, request))

    async def resume(
        self,
        user_id: UUID,
        workflow_id: UUID,
        decision: ApprovalDecision | None = None,
    ) -> WorkflowResult:
        """Continue after an approval or, without a decision, after a lost worker.

        Steps that had finished do not run again. One that was cut off does, within the
        agent's max_retries and, if it needs approval, after asking again.
        """
        return await self._run(await self._claim(user_id, workflow_id, decision))

    async def submit_decision(
        self, user_id: UUID, workflow_id: UUID, decision: ApprovalDecision
    ) -> WorkflowResult:
        return self._run_in_background(
            await self._claim(user_id, workflow_id, decision)
        )

    async def get(self, user_id: UUID, workflow_id: UUID) -> WorkflowResult:
        async with _storage_errors():
            run = await self._get_run(user_id, workflow_id)
            snapshot = await self._graph.aget_state(_config(workflow_id))
        return _result(workflow_id, run.status, run.error, snapshot)

    async def history(self, user_id: UUID, workflow_id: UUID) -> list[AgentEventRead]:
        """Return what happened in the workflow, oldest first."""
        async with _storage_errors():
            await self._get_run(user_id, workflow_id)
            events = await self._runs.list_events(workflow_id)
        return [AgentEventRead.model_validate(event) for event in events]

    async def recover_lost(self) -> int:
        """Continue workflows whose worker was lost, in the background.

        Any number of workers can do this at once, because each workflow is claimed.
        """
        limit = MAX_RECOVERED - len(self._running)
        if limit <= 0:
            return 0
        async with _storage_errors():
            lost = await self._runs.find_lost_workflows(limit)
        recovered = 0
        for user_id, workflow_id in lost:
            try:
                job = await self._claim(user_id, workflow_id, None)
            except (WorkflowConflictError, WorkflowNotFoundError):
                continue  # Another worker was faster, or it was deleted.
            self._run_in_background(job)
            recovered += 1
        return recovered

    def start_recovery(self) -> None:
        """Look for lost workflows regularly, until the executor is closed."""
        self._recovery = asyncio.create_task(self._recover_regularly())

    async def close(self) -> None:
        """Stop everything. Other workers can take over the workflows at once."""
        tasks = [*self._running]
        if self._recovery is not None:
            tasks.append(self._recovery)
        await _stop(*tasks)

    async def _recover_regularly(self) -> None:
        while True:
            await asyncio.sleep(RECOVERY_SECONDS)
            try:
                await self.recover_lost()
            except Exception as error:  # The next time may work.
                logger.error("Workflow recovery failed", extra=error_details(error))

    async def _create(self, user_id: UUID, request: WorkflowRequest) -> _Job:
        async with _storage_errors():
            profile_id = await self._runs.get_profile_id(user_id)
            if profile_id is None:
                raise ProfileRequiredError
            run, lease = await self._runs.create_workflow(
                profile_id, request.model_dump(mode="json", exclude_none=True)
            )
        logger.info(
            "Workflow started",
            extra={"workflow_id": run.id, "user_id": user_id, "profile_id": profile_id},
        )
        return _Job(user_id, lease, _first_state(user_id, run))

    async def _claim(
        self, user_id: UUID, workflow_id: UUID, decision: ApprovalDecision | None
    ) -> _Job:
        async with _storage_errors():
            run = await self._get_run(user_id, workflow_id)
            awaiting = run.status == RunStatus.AWAITING_APPROVAL
            if awaiting and decision is None:
                raise WorkflowConflictError("The workflow is waiting for a decision.")
            if decision is not None:
                if not awaiting:
                    raise WorkflowConflictError(
                        "The workflow is not waiting for a decision."
                    )
                # Before claiming, so that an outdated decision does not get in the way
                # of the right one.
                await self._check_decision(workflow_id, decision)
            lease = await self._runs.claim_workflow(workflow_id, awaiting=awaiting)
            if lease is None:
                raise WorkflowConflictError
            try:
                if decision is not None:
                    # Again, because it may have moved on to another request meanwhile.
                    await self._check_decision(workflow_id, decision)
                    input = resume_with(decision)
                else:
                    snapshot = await self._graph.aget_state(_config(workflow_id))
                    # If it was lost before the first checkpoint, start from the
                    # beginning.
                    input = None if snapshot.values else _first_state(user_id, run)
            except WorkflowConflictError:
                await self._runs.update_workflow(lease, RunStatus.AWAITING_APPROVAL)
                raise
            except STORAGE_ERRORS:
                await self._release(lease)
                raise
        logger.info(
            "Workflow resumed", extra={"workflow_id": workflow_id, "user_id": user_id}
        )
        return _Job(user_id, lease, input)

    async def _check_decision(
        self, workflow_id: UUID, decision: ApprovalDecision
    ) -> None:
        request = approval_request(await self._graph.aget_state(_config(workflow_id)))
        if request is None or request.approval_id != decision.approval_id:
            raise WorkflowConflictError(
                "The decision is not about the current approval request."
            )

    async def _get_run(self, user_id: UUID, workflow_id: UUID) -> AgentRun:
        run = await self._runs.get_workflow(user_id, workflow_id)
        if run is None:
            raise WorkflowNotFoundError
        return run

    def _run_in_background(self, job: _Job) -> WorkflowResult:
        task = asyncio.create_task(self._run_and_log(job))
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        return WorkflowResult(
            workflow_id=job.lease.workflow_id, status=RunStatus.RUNNING
        )

    async def _run_and_log(self, job: _Job) -> None:
        try:
            await self._run(job)
        except Exception as error:
            logger.error(
                "Workflow stopped",
                extra={"workflow_id": job.lease.workflow_id} | error_details(error),
            )

    async def _run(self, job: _Job) -> WorkflowResult:
        lease = job.lease
        try:
            async with _storage_errors():
                return await self._run_while_leased(lease, job.input)
        except (asyncio.CancelledError, WorkflowUnavailableError):
            # A shutdown or a failed database. Someone else can continue.
            await self._release(lease)
            raise
        except LeaseLostError:
            if await self._was_deleted(job.user_id, lease.workflow_id):
                raise WorkflowNotFoundError from None
            raise WorkflowConflictError("Another worker continues it.") from None
        except Exception:
            # A mistake in our code, so resuming would only repeat it.
            with suppress(LeaseLostError):
                await self._runs.update_workflow(
                    lease, RunStatus.FAILED, error=AgentError.message
                )
            raise

    async def _run_while_leased(
        self, lease: Lease, input: WorkflowState | Command | None
    ) -> WorkflowResult:
        work = asyncio.create_task(self._run_graph(lease, input))
        keeper = asyncio.create_task(self._keep_lease(lease))
        try:
            await asyncio.wait({work, keeper}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                raise LeaseLostError
            return await work
        finally:
            # Also waits until the agent has really stopped.
            await _stop(work, keeper)

    async def _keep_lease(self, lease: Lease) -> None:
        """Renew the lease, and return when it is lost or about to expire.

        The second case is for when the database cannot be reached: another worker
        might reach it, so stop before that one is allowed to take over.
        """
        renew_seconds = agent_runs.RENEW_SECONDS
        expires_at = time.monotonic() + agent_runs.LEASE_SECONDS
        # Until the next result: one pause and one request.
        while time.monotonic() + 2 * renew_seconds < expires_at:
            await asyncio.sleep(renew_seconds)
            asked_at = time.monotonic()
            try:
                async with asyncio.timeout(renew_seconds):
                    await self._runs.renew_lease(lease)
            except LeaseLostError:
                return
            except (*STORAGE_ERRORS, TimeoutError) as error:
                logger.warning("Lease was not renewed", extra=error_details(error))
            else:
                expires_at = asked_at + agent_runs.LEASE_SECONDS

    async def _release(self, lease: Lease) -> None:
        # If this fails, the lease simply expires.
        with suppress(LeaseLostError, TimeoutError, *STORAGE_ERRORS):
            async with asyncio.timeout(RELEASE_TIMEOUT_SECONDS):
                await self._runs.release_lease(lease)

    async def _run_graph(
        self, lease: Lease, input: WorkflowState | Command | None
    ) -> WorkflowResult:
        config = _config(lease.workflow_id)
        # LangGraph would send all texts to LangSmith if its variables were set on
        # this machine. Creators have not agreed to that.
        with tracing_context(enabled=False):
            async for update in self._graph.astream(
                input,
                config,
                context=lease,
                stream_mode="updates",
                # Save each step before the next one starts, so that a finished step
                # never runs twice.
                durability="sync",
            ):
                for node, changes in update.items():
                    await self._record(lease, node, changes)
        snapshot = await self._graph.aget_state(config)
        state: WorkflowState = snapshot.values
        status = RunStatus(state["execution_status"])
        error = state["errors"][-1]["message"] if status == RunStatus.FAILED else None
        await self._runs.update_workflow(
            lease, status, output=state["final_result"], error=error
        )
        logger.info(
            "Workflow paused or ended",
            extra={"workflow_id": lease.workflow_id, "status": status},
        )
        return _result(lease.workflow_id, status, error, snapshot)

    async def _record(self, lease: Lease, node: str, changes: Any) -> None:
        if node == "__interrupt__":
            await self._runs.add_event(lease, "approval_requested", {})
            return
        payload = {key: changes[key] for key in EVENT_FIELDS if key in changes}
        if changes.get("errors"):
            payload["error"] = changes["errors"][-1]["code"]
        await self._runs.add_event(lease, node, payload)

    async def _was_deleted(self, user_id: UUID, workflow_id: UUID) -> bool:
        """Whether the creator deleted their profile while the workflow ran.

        Then also delete the states that were saved after that.
        """
        async with _storage_errors():
            if await self._runs.get_workflow(user_id, workflow_id) is not None:
                return False
            await self._checkpointer.adelete_thread(str(workflow_id))
        return True


async def _stop(*tasks: asyncio.Task[Any]) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _result(
    workflow_id: UUID, status: RunStatus, error: str | None, snapshot: StateSnapshot
) -> WorkflowResult:
    state: WorkflowState = snapshot.values
    # Nothing was saved yet, or only LangGraph's own first checkpoint, which has just the
    # fields that nodes add to.
    if "execution_status" not in state:
        return WorkflowResult(workflow_id=workflow_id, status=status, error=error)
    # The status and the state are read one after the other, so the state can already be
    # further. Only show what belongs to the status.
    awaiting = status == RunStatus.AWAITING_APPROVAL
    return WorkflowResult(
        workflow_id=workflow_id,
        status=status,
        final_result=state["final_result"] if status == RunStatus.SUCCEEDED else None,
        intermediate_results=results_in_order(state),
        error=error,
        errors=[WorkflowErrorRead.model_validate(item) for item in state["errors"]],
        approval_request=approval_request(snapshot) if awaiting else None,
    )


def _config(workflow_id: UUID) -> dict[str, Any]:
    # LangGraph copies what is in "configurable" to the saved metadata.
    return {
        "configurable": {"thread_id": str(workflow_id)},
        "recursion_limit": RECURSION_LIMIT,
    }


def _first_state(user_id: UUID, run: AgentRun) -> WorkflowState:
    request = WorkflowRequest.model_validate(run.input)
    return initial_state(
        workflow_id=run.id,
        user_id=user_id,
        creator_profile_id=run.creator_profile_id,
        user_request=request.user_request,
        task_type=request.task_type,
        requested_agent=request.agent_name,
        asset_id=request.asset_id,
    )


@asynccontextmanager
async def _storage_errors() -> AsyncIterator[None]:
    try:
        yield
    except STORAGE_ERRORS as error:
        logger.error("Workflow storage failed", extra=error_details(error))
        raise WorkflowUnavailableError from error
