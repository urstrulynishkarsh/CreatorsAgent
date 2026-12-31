"""Tests for the health endpoints and CORS."""

from collections.abc import Callable

from fastapi.testclient import TestClient

from app.config import get_settings


def test_health_returns_name_and_version(client: TestClient) -> None:
    settings = get_settings()
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "name": settings.app_name,
        "version": settings.app_version,
    }


def test_ready_when_all_services_are_up(
    client: TestClient, set_infrastructure: Callable[..., None]
) -> None:
    set_infrastructure(postgres=True, redis=True)
    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"postgres": True, "redis": True},
    }


def test_not_ready_when_a_service_is_down(
    client: TestClient, set_infrastructure: Callable[..., None]
) -> None:
    set_infrastructure(postgres=True, redis=False)
    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"postgres": True, "redis": False},
    }


def test_cors_allows_only_configured_origins(client: TestClient) -> None:
    allowed = get_settings().cors_origins[0]
    accepted = client.get("/health", headers={"Origin": allowed})
    rejected = client.get("/health", headers={"Origin": "https://not-allowed.example"})

    assert accepted.headers["access-control-allow-origin"] == allowed
    assert "access-control-allow-origin" not in rejected.headers
