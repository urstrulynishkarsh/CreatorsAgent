"""FastAPI entry point. Run from backend/ with: uvicorn app.main:app --reload"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.agents.analytics import AnalyticsAgent, AnalyticsWithoutMemoryAgent
from app.agents.base.base_agent import AgentServices
from app.agents.example import EchoAgent
from app.agents.executor import WorkflowExecutor
from app.agents.orchestration.checkpoint import open_checkpointer
from app.agents.registry import AgentRegistry
from app.agents.strategy import StrategyAgent, StrategyWithoutMemoryAgent
from app.agents.trend_research import (
    TrendResearchAgent,
    TrendResearchWithoutMemoryAgent,
)
from app.agents.video_intelligence import (
    VideoIntelligenceAgent,
    VideoTranscriptOnlyAgent,
)
from app.analytics.maintenance import maintain_regularly
from app.analytics.service import AnalyticsService
from app.api import (
    accounts,
    analytics,
    auth,
    creator,
    health,
    llm,
    research,
    strategy,
    system,
    videos,
    workflows,
)
from app.config import get_settings
from app.errors import register_error_handling
from app.llm.services.llm_service import LLMService
from app.logging_config import configure_logging
from app.research.service import ResearchService
from app.schemas.errors import ErrorResponse
from app.services.infrastructure import Infrastructure
from app.services.research_reports import remove_expired_regularly
from app.video.service import VideoService

settings = get_settings()

configure_logging(settings.log_level)
logger = logging.getLogger(__name__)


def create_registry() -> AgentRegistry:
    """Register every agent here."""
    registry = AgentRegistry()
    registry.register(EchoAgent())
    registry.register(TrendResearchAgent())
    registry.register(TrendResearchWithoutMemoryAgent())
    registry.register(AnalyticsAgent())
    registry.register(AnalyticsWithoutMemoryAgent())
    registry.register(StrategyAgent())
    registry.register(StrategyWithoutMemoryAgent())
    registry.register(VideoIntelligenceAgent())
    registry.register(VideoTranscriptOnlyAgent())
    return registry


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create the service clients at startup and close them at shutdown."""
    logger.info(
        "Starting %s",
        settings.app_name,
        extra={"version": settings.app_version, "environment": settings.app_env},
    )
    if not settings.jwt_secret_key.get_secret_value():
        logger.warning("JWT_SECRET_KEY is not set, so authentication is unavailable")
    if not settings.llm_model:
        logger.warning("LLM_MODEL is not set, so text generation is unavailable")
    app.state.infrastructure = Infrastructure(settings)
    app.state.llm = LLMService(settings)
    session_factory = app.state.infrastructure.session_factory
    research_service = ResearchService(settings, app.state.infrastructure)
    app.state.analytics = AnalyticsService(settings, app.state.infrastructure)
    app.state.videos = VideoService(settings, app.state.infrastructure, app.state.llm)
    cleanup = [
        asyncio.create_task(
            remove_expired_regularly(session_factory, settings.youtube_retention_days)
        ),
        asyncio.create_task(maintain_regularly(app.state.analytics, session_factory)),
        asyncio.create_task(app.state.videos.clean_regularly()),
    ]
    async with open_checkpointer(settings) as checkpointer:
        app.state.workflows = WorkflowExecutor(
            create_registry(),
            AgentServices(
                app.state.llm,
                session_factory,
                research_service,
                app.state.analytics,
                app.state.videos,
            ),
            checkpointer,
        )
        app.state.workflows.start_recovery()
        yield
        # Before closing what the workflows use.
        await app.state.workflows.close()
    for task in cleanup:
        task.cancel()
    await asyncio.gather(*cleanup, return_exceptions=True)
    await app.state.videos.close()
    await app.state.analytics.close()
    await research_service.close()
    await app.state.llm.close()
    await app.state.infrastructure.close()
    logger.info("Stopped %s", settings.app_name)


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Backend of CreatorOS, an AI platform for YouTube and Instagram creators.",
    openapi_tags=[
        {"name": "health", "description": "Liveness and readiness checks."},
        {"name": "auth", "description": "Registration, login, and sessions."},
        {"name": "creator", "description": "The creator's profile and memories."},
        {"name": "llm", "description": "Text generation with language models."},
        {"name": "workflows", "description": "Tasks that agents do for the creator."},
        {"name": "research", "description": "What agents found in public sources."},
        {"name": "accounts", "description": "Connected YouTube and Instagram accounts."},
        {"name": "analytics", "description": "What the creator's own numbers show."},
        {"name": "strategy", "description": "Content strategies and calendars."},
        {"name": "videos", "description": "Uploaded videos and what is in them."},
        {"name": "system", "description": "Information about the running system."},
    ],
    responses={500: {"model": ErrorResponse, "description": "Unexpected error"}},
    lifespan=lifespan,
)

register_error_handling(app)

# Browsers block the frontend's requests unless its origin is listed here.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    # Lets those origins send the refresh token cookie.
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(auth.router, prefix="/api/v1")
app.include_router(creator.router, prefix="/api/v1")
app.include_router(llm.router, prefix="/api/v1")
app.include_router(workflows.router, prefix="/api/v1")
app.include_router(research.router, prefix="/api/v1")
app.include_router(accounts.router, prefix="/api/v1")
app.include_router(analytics.router, prefix="/api/v1")
app.include_router(strategy.router, prefix="/api/v1")
app.include_router(videos.router, prefix="/api/v1")
app.include_router(system.router, prefix="/api/v1")
