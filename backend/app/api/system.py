"""Information about the running system, for people and dashboards."""

from fastapi import APIRouter

from app.dependencies import InfrastructureDep, SettingsDep
from app.schemas.system import ServiceStates, SystemInfoResponse, SystemStatusResponse

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/info", summary="Application name, version, and environment")
async def system_info(settings: SettingsDep) -> SystemInfoResponse:
    """Identify which build is running and where."""
    return SystemInfoResponse(
        name=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
    )


@router.get("/status", summary="State of the backend and its services")
async def system_status(infrastructure: InfrastructureDep) -> SystemStatusResponse:
    """Report which services are up.

    Always returns 200, even when a service is down: the report itself succeeded.
    Use `/ready` when the status code should reflect the result.
    """
    result = await infrastructure.check()
    return SystemStatusResponse(
        status="operational" if result.all_up else "degraded",
        services=ServiceStates(
            backend="up",
            postgres="up" if result.postgres else "down",
            redis="up" if result.redis else "down",
        ),
    )
