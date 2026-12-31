"""FastAPI entry point. Run from backend/ with: uvicorn app.main:app --reload"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import auth, creator, health, llm, system
from app.config import get_settings
from app.errors import register_error_handling
from app.llm.services.llm_service import LLMService
from app.logging_config import configure_logging
from app.schemas.errors import ErrorResponse
from app.services.infrastructure import Infrastructure

settings = get_settings()

configure_logging(settings.log_level)
logger = logging.getLogger(__name__)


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
    yield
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
app.include_router(system.router, prefix="/api/v1")
