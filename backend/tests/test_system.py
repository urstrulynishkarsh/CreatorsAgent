"""Tests for the system endpoints and the API documentation."""

from collections.abc import Callable

from fastapi.testclient import TestClient

from app.config import get_settings


def test_info_returns_only_name_version_and_environment(client: TestClient) -> None:
    settings = get_settings()
    response = client.get("/api/v1/system/info")

    assert response.status_code == 200
    # An exact match, so a setting such as a password cannot slip in.
    assert response.json() == {
        "name": settings.app_name,
        "version": settings.app_version,
        "environment": settings.app_env,
    }


def test_status_is_operational_when_all_services_are_up(
    client: TestClient, set_infrastructure: Callable[..., None]
) -> None:
    set_infrastructure(postgres=True, redis=True)
    response = client.get("/api/v1/system/status")

    assert response.status_code == 200
    assert response.json() == {
        "status": "operational",
        "services": {"backend": "up", "postgres": "up", "redis": "up"},
    }


def test_status_is_degraded_but_still_200_when_a_service_is_down(
    client: TestClient, set_infrastructure: Callable[..., None]
) -> None:
    set_infrastructure(postgres=False, redis=True)
    response = client.get("/api/v1/system/status")

    assert response.status_code == 200
    assert response.json() == {
        "status": "degraded",
        "services": {"backend": "up", "postgres": "down", "redis": "up"},
    }


def test_docs_list_every_endpoint(client: TestClient) -> None:
    assert client.get("/docs").status_code == 200
    assert set(client.get("/openapi.json").json()["paths"]) == {
        "/health",
        "/ready",
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/refresh",
        "/api/v1/auth/logout",
        "/api/v1/auth/me",
        "/api/v1/creator/profile",
        "/api/v1/creator/memories",
        "/api/v1/creator/memories/{memory_id}",
        "/api/v1/llm/health",
        "/api/v1/llm/models",
        "/api/v1/llm/generate",
        "/api/v1/llm/generate-json",
        "/api/v1/llm/stream",
        "/api/v1/workflows",
        "/api/v1/workflows/{workflow_id}",
        "/api/v1/workflows/{workflow_id}/history",
        "/api/v1/workflows/{workflow_id}/resume",
        "/api/v1/research/reports/{report_id}",
        "/api/v1/accounts",
        "/api/v1/accounts/{account_id}",
        "/api/v1/accounts/{platform}/connect",
        "/api/v1/accounts/{platform}/callback",
        "/api/v1/analytics/reports/{report_id}",
        "/api/v1/strategy/generate",
        "/api/v1/strategy/reports",
        "/api/v1/strategy/reports/{report_id}",
        "/api/v1/videos",
        "/api/v1/videos/options",
        "/api/v1/videos/{video_id}",
        "/api/v1/videos/{video_id}/analysis",
        "/api/v1/system/info",
        "/api/v1/system/status",
    }
