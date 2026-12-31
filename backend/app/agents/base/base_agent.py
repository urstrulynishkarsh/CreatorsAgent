"""The interface of all agents."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.analytics.service import AnalyticsService
from app.llm.schemas import LLMResponse
from app.llm.services.llm_service import LLMService
from app.research.service import ResearchService
from app.video.service import VideoService


@dataclass(frozen=True)
class AgentServices:
    """The application's own services, shared by all agents and never saved.

    For the creator's profile and memories, open a session and use app.services.profiles
    and app.services.memories with the ids in AgentContext. Close the session before
    calling a model.
    """

    llm: LLMService
    session_factory: async_sessionmaker[AsyncSession]
    research: ResearchService
    analytics: AnalyticsService
    video: VideoService


@dataclass(frozen=True)
class AgentTask:
    """The part of the workflow's state that an agent works with."""

    task_type: str
    user_request: str
    # The request, the agents' messages, and the creator's comments, oldest first.
    messages: list[dict[str, str]]
    # What the earlier steps of the plan returned, in order.
    previous_results: list[dict[str, Any]]
    # The file that the task is about, as the client gave it: check that it is theirs.
    asset_id: UUID | None = None


@dataclass(frozen=True)
class AgentContext:
    """Whom the agent works for, and what it can use."""

    user_id: UUID
    creator_profile_id: UUID
    workflow_id: UUID
    # The same when a step is retried or resumed, so it can serve as the idempotency
    # key of an external call that must not happen twice.
    task_id: UUID
    # This attempt's row in agent_runs, for example for CreatorMemory.source_run_id.
    run_id: UUID
    services: AgentServices
    llm_calls: list[tuple[str, LLMResponse]] = field(default_factory=list)

    def record_llm_call(self, prompt: str, response: LLMResponse) -> None:
        """Call this after every model call, so the run has its model and cost.

        It also counts when the agent fails afterwards.
        """
        self.llm_calls.append((prompt, response))


@dataclass(frozen=True)
class AgentResult:
    # Plain JSON values, without credentials.
    output: dict[str, Any]
    # Something to tell the creator and the following agents.
    message: str | None = None


class BaseAgent(ABC):
    """One instance serves all workflows at once, so keep nothing about a task in it.

    All workflows share one thread. Run anything that blocks or calculates for long with
    asyncio.to_thread, or the whole API stops, and the workflows lose their leases.

    A workflow resumes by itself after a crash, but nobody can know whether an agent
    that was cut off had already acted. So an agent that changes something outside this
    application must
    - set `requires_approval`, so that the creator is asked before another attempt,
    - pass the context's task_id as the idempotency key, or use it to look up whether
      the change was made, because only the other service can rule out a repetition,
    - raise AgentTemporaryError only if the change was certainly not made.
    """

    # Lowercase letters, digits, and underscores. Stored with every run.
    agent_name: ClassVar[str]
    description: ClassVar[str]
    # What it can do, for finding it.
    capabilities: ClassVar[frozenset[str]]
    # The tasks that a plan can give it.
    task_types: ClassVar[frozenset[str]]

    # Pause until the creator agrees, before the agent runs.
    requires_approval: ClassVar[bool] = False
    # For each attempt.
    timeout_seconds: ClassVar[float] = 300
    # How often to repeat after an error whose `retryable` is true, or an interruption.
    # With 0, the agent never starts twice for the same step.
    max_retries: ClassVar[int] = 2

    @abstractmethod
    async def execute(self, task: AgentTask, context: AgentContext) -> AgentResult:
        """Do the task, or raise an AgentError."""

    def validate_input(self, task: AgentTask) -> None:
        """Raise AgentInputError for a task that the agent cannot do."""

    def validate_output(self, result: AgentResult) -> None:
        """Raise AgentOutputError for a result that must not be used."""

    async def health_check(self, services: AgentServices) -> bool:
        """Whether everything the agent depends on is available."""
        return True
