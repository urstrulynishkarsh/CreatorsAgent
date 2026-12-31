"""Dependencies shared by the routers."""

import logging
from collections.abc import AsyncIterator, Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.executor import WorkflowExecutor
from app.analytics.service import AnalyticsService
from app.config import Settings, get_settings
from app.llm.services.llm_service import LLMService
from app.models import User
from app.models.enums import UserRole
from app.services import auth
from app.services.infrastructure import Infrastructure
from app.services.rate_limit import (
    RateLimit,
    RateLimitExceededError,
    RateLimitUnavailableError,
    count_attempt,
)
from app.video.service import VideoService

logger = logging.getLogger(__name__)


def get_infrastructure(request: Request) -> Infrastructure:
    """Return the instance created at startup in app.main.lifespan."""
    return request.app.state.infrastructure


SettingsDep = Annotated[Settings, Depends(get_settings)]
InfrastructureDep = Annotated[Infrastructure, Depends(get_infrastructure)]


def get_llm(request: Request) -> LLMService:
    """Return the instance created at startup in app.main.lifespan."""
    return request.app.state.llm


LLMDep = Annotated[LLMService, Depends(get_llm)]


def get_workflows(request: Request) -> WorkflowExecutor:
    """Return the instance created at startup in app.main.lifespan."""
    return request.app.state.workflows


WorkflowsDep = Annotated[WorkflowExecutor, Depends(get_workflows)]


def get_analytics(request: Request) -> AnalyticsService:
    """Return the instance created at startup in app.main.lifespan."""
    return request.app.state.analytics


AnalyticsDep = Annotated[AnalyticsService, Depends(get_analytics)]


def get_videos(request: Request) -> VideoService:
    """Return the instance created at startup in app.main.lifespan."""
    return request.app.state.videos


VideosDep = Annotated[VideoService, Depends(get_videos)]


async def get_session(infrastructure: InfrastructureDep) -> AsyncIterator[AsyncSession]:
    """Open one database session per request.

    Call `await session.commit()` to save. Anything uncommitted is rolled back,
    including when the request fails.
    """
    async with infrastructure.session_factory() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]


def require_auth_configured(settings: SettingsDep) -> None:
    """Refuse to continue without a signing key."""
    if not settings.jwt_secret_key.get_secret_value():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Authentication is not configured."
        )


def _unauthorized() -> HTTPException:
    # The same answer whatever is wrong, so it does not help an attacker.
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Not authenticated.",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    session: SessionDep,
    settings: SettingsDep,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
    ],
    _: Annotated[None, Depends(require_auth_configured)],
) -> User | None:
    """Return the user, or None when the request has no access token.

    A token that is invalid, expired, or revoked is an error, not a guest. Use this
    for routes that also serve guests, and CurrentUserDep for all others.
    """
    if credentials is None:
        return None
    try:
        return await auth.authenticate(session, settings, credentials.credentials)
    except auth.InvalidTokenError:
        raise _unauthorized() from None


async def require_authenticated_user(
    user: Annotated[User | None, Depends(get_current_user)],
) -> User:
    if user is None:
        raise _unauthorized()
    return user


CurrentUserDep = Annotated[User, Depends(require_authenticated_user)]


def require_role(*roles: UserRole) -> Callable[..., User]:
    """Allow only some roles: `Depends(require_role(UserRole.ADMIN))`."""

    def check(user: CurrentUserDep) -> User:
        if user.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Not allowed.")
        return user

    return check


async def limit_rate(infrastructure: Infrastructure, limit: RateLimit, who: str) -> None:
    try:
        await count_attempt(infrastructure.redis, limit, who)
    except RateLimitExceededError as error:
        logger.warning("Rate limit reached", extra={"limit": limit.name})
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many attempts. Try again later.",
            headers={"Retry-After": str(error.retry_after)},
        ) from None
    except RateLimitUnavailableError as error:
        # Without counting, passwords could be guessed freely, so stop instead.
        logger.error("Rate limiting unavailable", exc_info=error)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The service is temporarily unavailable.",
        ) from None
