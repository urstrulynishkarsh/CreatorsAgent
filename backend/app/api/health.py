"""Liveness and readiness endpoints."""

import asyncio
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])

CHECK_TIMEOUT_SECONDS = 2.0


class HealthResponse(BaseModel):
    status: Literal["ok"]
    name: str
    version: str


class ReadyResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, bool]


async def is_reachable(host: str, port: int) -> bool:
    """Return whether a TCP connection to host:port can be opened."""
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
            _, writer = await asyncio.open_connection(host, port)
            writer.close()
            await writer.wait_closed()
    except OSError as error:  # TimeoutError is a subclass of OSError.
        logger.warning("Cannot reach %s:%s: %r", host, port, error)
        return False
    return True


@router.get("/health")
async def health(settings: Annotated[Settings, Depends(get_settings)]) -> HealthResponse:
    """Liveness: the process is running. Does not depend on other services."""
    return HealthResponse(
        status="ok", name=settings.app_name, version=settings.app_version
    )


@router.get("/ready", responses={503: {"model": ReadyResponse}})
async def ready(
    response: Response, settings: Annotated[Settings, Depends(get_settings)]
) -> ReadyResponse:
    """Readiness: PostgreSQL and Redis accept connections, otherwise 503.

    This only checks the network. Replace it with real queries once the
    database layer exists.
    """
    postgres, redis = await asyncio.gather(
        is_reachable(settings.postgres_host, settings.postgres_port),
        is_reachable(settings.redis_host, settings.redis_port),
    )
    all_ready = postgres and redis
    if not all_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadyResponse(
        status="ready" if all_ready else "not_ready",
        checks={"postgres": postgres, "redis": redis},
    )
