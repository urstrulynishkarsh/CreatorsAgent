"""Tests for the health endpoints and CORS. No running services are needed."""

import pytest
from fastapi.testclient import TestClient

from app.api import health
from app.config import get_settings
from app.main import app

client = TestClient(app)


def stub_reachable(monkeypatch: pytest.MonkeyPatch, reachable_ports: set[int]) -> None:
    """Replace the network check so only the given ports appear to be open."""

    async def fake_is_reachable(host: str, port: int) -> bool:
        return port in reachable_ports

    monkeypatch.setattr(health, "is_reachable", fake_is_reachable)


def test_health_returns_name_and_version() -> None:
    settings = get_settings()
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "name": settings.app_name,
        "version": settings.app_version,
    }


def test_ready_when_all_services_are_reachable(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    stub_reachable(monkeypatch, {settings.postgres_port, settings.redis_port})
    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"postgres": True, "redis": True},
    }


def test_not_ready_when_a_service_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_reachable(monkeypatch, {get_settings().postgres_port})
    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"postgres": True, "redis": False},
    }


def test_cors_allows_only_configured_origins() -> None:
    allowed = get_settings().cors_origins[0]
    accepted = client.get("/health", headers={"Origin": allowed})
    rejected = client.get("/health", headers={"Origin": "https://not-allowed.example"})

    assert accepted.headers["access-control-allow-origin"] == allowed
    assert "access-control-allow-origin" not in rejected.headers
