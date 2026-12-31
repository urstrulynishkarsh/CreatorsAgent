"""The one way for agents to do research in public sources."""

import logging
from uuid import UUID

import httpx2

from app.config import Settings
from app.research.base import ResearchProvider
from app.research.exceptions import (
    ResearchError,
    ResearchLimitError,
    ResearchNotConfiguredError,
    ResearchUnavailableError,
)
from app.research.providers.tavily import TavilyProvider
from app.research.providers.youtube import YouTubeProvider
from app.research.schemas import ResearchFindings, ResearchQuery
from app.services.infrastructure import Infrastructure
from app.services.rate_limit import (
    RateLimit,
    RateLimitExceededError,
    RateLimitUnavailableError,
    count_attempt,
)

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 15.0

# All creators share the provider's quota: YouTube allows 100 searches a day, and one
# research run uses up to three of them.
RUNS_PER_DAY = RateLimit("research-day", attempts=5, window_seconds=24 * 60 * 60)


class ResearchService:
    """Create one for the application's lifetime, since it keeps connections open."""

    def __init__(
        self,
        settings: Settings,
        infrastructure: Infrastructure,
        client: httpx2.AsyncClient | None = None,
    ) -> None:
        self._infrastructure = infrastructure
        self._client = client or httpx2.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS)
        self._providers, self._missing = create_providers(settings, self._client)

    async def close(self) -> None:
        await self._client.aclose()

    @property
    def is_configured(self) -> bool:
        return bool(self._providers)

    async def reserve(self, user_id: UUID) -> None:
        """Count one run of the creator. Call this before any work that costs money."""
        if not self.is_configured:
            raise ResearchNotConfiguredError("No research source is configured.")
        try:
            await count_attempt(self._infrastructure.redis, RUNS_PER_DAY, str(user_id))
        except RateLimitExceededError:
            raise ResearchLimitError from None
        except RateLimitUnavailableError as error:
            raise ResearchUnavailableError from error

    async def research(self, query: ResearchQuery) -> ResearchFindings:
        """Ask every provider, and return everything they found.

        If only some of them fail, the findings say so. If nothing was found because
        of a failure, that is an error.
        """
        if not self.is_configured:
            raise ResearchNotConfiguredError("No research source is configured.")
        whole = ResearchFindings(limitations=[*self._missing])
        errors: list[ResearchError] = []
        for provider in self._providers:
            try:
                findings = await _ask(provider, query)
            except ResearchError as error:
                errors.append(error)
                whole.limitations.append(
                    f"{provider.title} research failed: {error.message}"
                )
                continue
            whole.sources += findings.sources
            whole.limitations += findings.limitations
            if findings.competitors_found is not None:
                whole.competitors_found = [
                    *(whole.competitors_found or []),
                    *findings.competitors_found,
                ]
        if errors and not whole.sources:
            # One that a retry may solve comes first.
            raise max(errors, key=lambda error: error.retryable)
        return whole


async def _ask(provider: ResearchProvider, query: ResearchQuery) -> ResearchFindings:
    try:
        return await provider.research(query)
    except (AttributeError, LookupError, TypeError, ValueError) as error:
        # The answer did not have the expected structure. Without the exception's text,
        # which can quote it.
        logger.warning(
            "Research answer could not be read",
            extra={"provider": provider.name, "error": type(error).__name__},
        )
        raise ResearchError from error


def create_providers(
    settings: Settings, client: httpx2.AsyncClient
) -> tuple[list[ResearchProvider], list[str]]:
    """Return the providers, and what to tell creators about those that are missing.

    Add new ones here.
    """
    providers: list[ResearchProvider] = []
    missing: list[str] = []

    def leave_out(provider: type[ResearchProvider], reason: str) -> None:
        logger.warning(
            "Research source is unavailable",
            extra={"provider": provider.name, "reason": reason},
        )
        missing.append(f"{provider.title} research is unavailable: it is not set up.")

    youtube_key = settings.youtube_api_key.get_secret_value()
    if not youtube_key:
        leave_out(YouTubeProvider, "YOUTUBE_API_KEY is not set")
    elif settings.is_deployed and not settings.youtube_cross_channel_approved:
        leave_out(YouTubeProvider, "YOUTUBE_CROSS_CHANNEL_APPROVED is not true")
    else:
        providers.append(YouTubeProvider(youtube_key, client))

    tavily_key = settings.tavily_api_key.get_secret_value()
    if not tavily_key:
        leave_out(TavilyProvider, "TAVILY_API_KEY is not set")
    else:
        providers.append(TavilyProvider(tavily_key, client))
    return providers, missing
