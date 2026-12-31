"""Runs workflows like the application does, for the tests with PostgreSQL."""

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from sqlalchemy import select, text

from app.agents.base.base_agent import AgentServices, BaseAgent
from app.agents.executor import WorkflowExecutor
from app.agents.orchestration.checkpoint import TABLES, open_checkpointer
from app.analytics.service import AnalyticsService
from app.config import Settings
from app.llm.services.llm_service import LLMService
from app.models import AgentRun, CreatorProfile, User
from app.research.service import ResearchService
from app.services.infrastructure import Infrastructure
from app.video.service import VideoService
from tests.workflows import make_registry


class App:
    """One process of the application. Leaving it is like a shutdown."""

    def __init__(
        self,
        infrastructure: Infrastructure,
        executor: WorkflowExecutor,
        services: AgentServices,
    ) -> None:
        self.infrastructure = infrastructure
        self.executor = executor
        self.services = services

    async def create_creator(self) -> UUID:
        async with self.infrastructure.session_factory() as session:
            user = User(email=f"{uuid.uuid4().hex}@example.com")
            session.add(CreatorProfile(user=user, name="Creator"))
            await session.commit()
            return user.id

    async def attempts(self, workflow_id: UUID) -> list[AgentRun]:
        async with self.infrastructure.session_factory() as session:
            query = select(AgentRun).where(AgentRun.parent_run_id == workflow_id)
            return list(await session.scalars(query.order_by(AgentRun.created_at)))

    async def execute(self, statement: str, **values: Any) -> Any:
        async with self.infrastructure.session_factory() as session:
            result = await session.execute(text(statement), values)
            await session.commit()
            return result

    async def lose_process(self, workflow_id: UUID) -> None:
        """Make it look as if the process had stopped reporting."""
        await self.execute(
            "UPDATE agent_runs SET status = 'running',"
            " lease_expires_at = now() - interval '1 second' WHERE id = :id",
            id=workflow_id,
        )

    async def count_states(self, workflow_id: UUID) -> int:
        total = 0
        for table in TABLES:
            result = await self.execute(
                f"SELECT count(*) FROM langgraph.{table} WHERE thread_id = :id",
                id=str(workflow_id),
            )
            total += result.scalar_one()
        return total


@asynccontextmanager
async def running_app(
    settings: Settings,
    *agents: BaseAgent,
    llm: LLMService | None = None,
    research: ResearchService | None = None,
    analytics: Callable[[Infrastructure], AnalyticsService] | None = None,
    video: Callable[[Infrastructure], VideoService] | None = None,
    **options: Any,
) -> AsyncIterator[App]:
    infrastructure = Infrastructure(settings)
    services = AgentServices(
        llm,
        infrastructure.session_factory,
        research,
        analytics and analytics(infrastructure),
        video and video(infrastructure),
    )
    try:
        async with open_checkpointer(settings) as checkpointer:
            executor = WorkflowExecutor(
                make_registry(*agents), services, checkpointer, **options
            )
            yield App(infrastructure, executor, services)
            await executor.close()
    finally:
        await infrastructure.close()
