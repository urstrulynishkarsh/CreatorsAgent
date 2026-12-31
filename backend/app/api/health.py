"""Liveness and readiness endpoints, for Docker and other orchestrators."""

from fastapi import APIRouter, Response, status

from app.dependencies import InfrastructureDep, SettingsDep
from app.schemas.health import HealthResponse, ReadyResponse

router = APIRouter(tags=["health"])


@router.get("/health", summary="Is the API running?")
async def health(settings: SettingsDep) -> HealthResponse:
    """Liveness: the process is running. Does not depend on other services."""
    return HealthResponse(
        status="ok", name=settings.app_name, version=settings.app_version
    )


@router.get(
    "/ready",
    summary="Can the API serve requests?",
    responses={
        503: {"model": ReadyResponse, "description": "PostgreSQL or Redis is down"}
    },
)
async def ready(response: Response, infrastructure: InfrastructureDep) -> ReadyResponse:
    """Readiness: PostgreSQL and Redis both answer a query, otherwise 503."""
    result = await infrastructure.check()
    if not result.all_up:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadyResponse(
        status="ready" if result.all_up else "not_ready",
        checks={"postgres": result.postgres, "redis": result.redis},
    )
