"""Records what workflows and their agents do, in agent_runs and agent_events.

A workflow is a run named WORKFLOW without a parent. Every attempt of an agent is a run
below it, with its own model, tokens, cost, and times. Events belong to the workflow.

Only the worker that holds a workflow's lease may run it. The lease is a random token
in the workflow's row, with an expiry time by the database's clock. Taking over writes a
new token, and every change below locks the row and compares the token first. So a worker
that lost its lease, for example because its machine was suspended, cannot change
anything any more: it gets a LeaseLostError.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.llm.schemas import LLMResponse
from app.models import AgentEvent, AgentRun, CreatorProfile
from app.models.enums import RunStatus

WORKFLOW = "workflow"

# How long after its last sign of life a worker is considered lost.
LEASE_SECONDS = 90.0
# Must fit into the lease several times, so that one failure does not matter.
RENEW_SECONDS = 20.0

INTERRUPTED = "The agent was interrupted before it finished."


class LeaseLostError(Exception):
    """Another worker has the workflow now, or it was deleted. Stop at once."""


@dataclass(frozen=True)
class Lease:
    workflow_id: UUID
    token: UUID


@dataclass(frozen=True)
class EarlierAttempts:
    """What is known about a step when it starts, also from workers that were lost."""

    total: int = 0
    # Cut off, so nobody knows how far they got.
    interrupted: int = 0
    # Set if one succeeded but its worker was lost before the state was saved.
    succeeded: AgentRun | None = None


def _expiry() -> ColumnElement[Any]:
    return func.now() + timedelta(seconds=LEASE_SECONDS)


def _is_lost() -> ColumnElement[bool]:
    return (AgentRun.status == RunStatus.RUNNING) & or_(
        AgentRun.lease_expires_at.is_(None), AgentRun.lease_expires_at < func.now()
    )


class AgentRunStore:
    """Every method uses its own short session, because agents can run for minutes."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_profile_id(self, user_id: UUID) -> UUID | None:
        async with self._session_factory() as session:
            return await session.scalar(
                select(CreatorProfile.id).where(CreatorProfile.user_id == user_id)
            )

    async def create_workflow(
        self, profile_id: UUID, input: dict[str, Any]
    ) -> tuple[AgentRun, Lease]:
        run = AgentRun(
            id=uuid4(),
            creator_profile_id=profile_id,
            agent_name=WORKFLOW,
            status=RunStatus.RUNNING,
            input=input,
            started_at=func.now(),
            lease_token=uuid4(),
            lease_expires_at=_expiry(),
        )
        async with self._session_factory() as session:
            session.add(run)
            await session.commit()
        return run, Lease(run.id, run.lease_token)

    async def get_workflow(self, user_id: UUID, workflow_id: UUID) -> AgentRun | None:
        """Return None also for a workflow of another creator."""
        async with self._session_factory() as session:
            return await session.scalar(
                select(AgentRun)
                .join(CreatorProfile, CreatorProfile.id == AgentRun.creator_profile_id)
                .where(
                    AgentRun.id == workflow_id,
                    AgentRun.agent_name == WORKFLOW,
                    AgentRun.parent_run_id.is_(None),
                    CreatorProfile.user_id == user_id,
                )
            )

    async def find_lost_workflows(self, limit: int) -> list[tuple[UUID, UUID]]:
        """Return the user and workflow ids, longest waiting first."""
        async with self._session_factory() as session:
            rows = await session.execute(
                select(CreatorProfile.user_id, AgentRun.id)
                .join(CreatorProfile, CreatorProfile.id == AgentRun.creator_profile_id)
                .where(
                    AgentRun.agent_name == WORKFLOW,
                    AgentRun.parent_run_id.is_(None),
                    _is_lost(),
                )
                .order_by(AgentRun.lease_expires_at.nulls_first())
                .limit(limit)
            )
            return [(user_id, workflow_id) for user_id, workflow_id in rows]

    async def claim_workflow(
        self, workflow_id: UUID, *, awaiting: bool
    ) -> Lease | None:
        """Take the lease of a workflow, so that only one caller can continue it.

        It must be waiting for approval or, if `awaiting` is false, have lost its
        worker. Returns None otherwise.
        """
        lease = Lease(workflow_id, uuid4())
        can_claim = (
            AgentRun.status == RunStatus.AWAITING_APPROVAL if awaiting else _is_lost()
        )
        async with self._session_factory() as session:
            claimed = await session.scalar(
                update(AgentRun)
                .where(AgentRun.id == workflow_id, can_claim)
                .values(
                    status=RunStatus.RUNNING,
                    lease_token=lease.token,
                    lease_expires_at=_expiry(),
                )
                .returning(AgentRun.id)
            )
            if claimed is None:
                return None
            # Attempts that the lost worker could not finish.
            await session.execute(
                update(AgentRun)
                .where(
                    AgentRun.parent_run_id == workflow_id,
                    AgentRun.status == RunStatus.RUNNING,
                )
                .values(
                    status=RunStatus.CANCELLED,
                    error=INTERRUPTED,
                    finished_at=func.now(),
                )
            )
            await session.commit()
        return lease

    async def renew_lease(self, lease: Lease) -> None:
        async with self._session_factory() as session:
            await self._lock(session, lease)
            await self._update(session, lease, lease_expires_at=_expiry())
            await session.commit()

    async def release_lease(self, lease: Lease) -> None:
        """Let another worker take over at once, instead of after the expiry."""
        async with self._session_factory() as session:
            await self._lock(session, lease)
            await self._update(session, lease, lease_token=None, lease_expires_at=None)
            await session.commit()

    async def check_lease(self, lease: Lease) -> None:
        async with self._session_factory() as session:
            await self._lock(session, lease)

    async def update_workflow(
        self,
        lease: Lease,
        status: RunStatus,
        *,
        output: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        """Save how the workflow ended or that it waits, and give up the lease."""
        waits = status == RunStatus.AWAITING_APPROVAL
        async with self._session_factory() as session:
            await self._lock(session, lease)
            await self._update(
                session,
                lease,
                status=status,
                output=output,
                error=error,
                finished_at=None if waits else func.now(),
                lease_token=None,
                lease_expires_at=None,
            )
            await session.commit()

    async def get_earlier_attempts(self, lease: Lease, task_id: UUID) -> EarlierAttempts:
        async with self._session_factory() as session:
            await self._lock(session, lease)
            found = await session.scalars(
                select(AgentRun).where(
                    AgentRun.parent_run_id == lease.workflow_id,
                    AgentRun.config["task_id"].astext == str(task_id),
                )
            )
            attempts = found.all()
        return EarlierAttempts(
            total=len(attempts),
            interrupted=sum(run.status == RunStatus.CANCELLED for run in attempts),
            succeeded=next(
                (run for run in attempts if run.status == RunStatus.SUCCEEDED), None
            ),
        )

    async def start_attempt(
        self,
        lease: Lease,
        *,
        profile_id: UUID,
        agent_name: str,
        task_type: str,
        task_id: UUID,
        attempt: int,
    ) -> UUID:
        run = AgentRun(
            id=uuid4(),
            creator_profile_id=profile_id,
            parent_run_id=lease.workflow_id,
            agent_name=agent_name,
            status=RunStatus.RUNNING,
            config={
                "task_id": str(task_id),
                "task_type": task_type,
                "attempt": attempt,
            },
            started_at=func.now(),
        )
        async with self._session_factory() as session:
            await self._lock(session, lease)
            session.add(run)
            await session.commit()
        return run.id

    async def finish_attempt(
        self,
        lease: Lease,
        run_id: UUID,
        llm_calls: Sequence[tuple[str, LLMResponse]],
        *,
        output: dict[str, Any] | None = None,
        message: str | None = None,
        error: str | None = None,
    ) -> None:
        async with self._session_factory() as session:
            await self._lock(session, lease)
            await session.execute(
                update(AgentRun)
                .where(AgentRun.id == run_id)
                .values(
                    status=RunStatus.SUCCEEDED if error is None else RunStatus.FAILED,
                    output=output,
                    # With the output, everything needed if the state is not saved.
                    config=AgentRun.config.concat({"message": message}),
                    error=error,
                    finished_at=func.now(),
                    **summarize(llm_calls),
                )
            )
            await session.commit()

    async def add_event(
        self, lease: Lease, event_type: str, payload: dict[str, Any]
    ) -> None:
        last = (
            select(func.coalesce(func.max(AgentEvent.sequence), 0))
            .where(AgentEvent.agent_run_id == lease.workflow_id)
            .scalar_subquery()
        )
        async with self._session_factory() as session:
            await self._lock(session, lease)
            session.add(
                AgentEvent(
                    agent_run_id=lease.workflow_id,
                    sequence=last + 1,
                    event_type=event_type,
                    payload=payload,
                )
            )
            await session.commit()

    async def list_events(self, workflow_id: UUID) -> Sequence[AgentEvent]:
        async with self._session_factory() as session:
            events = await session.scalars(
                select(AgentEvent)
                .where(AgentEvent.agent_run_id == workflow_id)
                .order_by(AgentEvent.sequence)
            )
            return events.all()

    @staticmethod
    async def _lock(session: AsyncSession, lease: Lease) -> None:
        """Make sure that the lease is ours, and stays so until the session ends."""
        held = await session.scalar(
            select(AgentRun.id)
            .where(
                AgentRun.id == lease.workflow_id,
                AgentRun.lease_token == lease.token,
            )
            .with_for_update()
        )
        if held is None:
            raise LeaseLostError

    @staticmethod
    async def _update(session: AsyncSession, lease: Lease, **values: Any) -> None:
        await session.execute(
            update(AgentRun).where(AgentRun.id == lease.workflow_id).values(**values)
        )


def summarize(llm_calls: Sequence[tuple[str, LLMResponse]]) -> dict[str, Any]:
    """Return the values of the run's model columns.

    A total is null if any part of it is unknown, since a partial sum would look exact.
    """
    if not llm_calls:
        return {}
    responses = [response for _, response in llm_calls]
    usages = [response.usage for response in responses]
    costs = [response.estimated_cost_usd for response in responses]
    is_counted = None not in usages
    return {
        "prompt": "\n\n---\n\n".join(prompt for prompt, _ in llm_calls),
        "model_version": ", ".join(
            dict.fromkeys(response.model for response in responses)
        )[:200],
        "input_tokens": sum(u.input_tokens for u in usages) if is_counted else None,
        "output_tokens": sum(u.output_tokens for u in usages) if is_counted else None,
        "cost_usd": None if None in costs else sum(costs),
    }
