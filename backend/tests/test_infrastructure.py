"""Tests for the service checks, using the real clients but no real services."""

import asyncio
import logging
import socket
import time
from collections.abc import Iterator

import pytest
from pydantic import SecretStr

from app.config import Settings
from app.services import infrastructure
from app.services.infrastructure import Infrastructure, InfrastructureStatus

PASSWORD = "p@ss:word/with#symbols"


@pytest.fixture
def silent_port() -> Iterator[int]:
    """A port that accepts connections but never answers."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server.getsockname()[1]


@pytest.fixture
def closed_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as server:
        return server.getsockname()[1]


def settings_for(port: int) -> Settings:
    return Settings(
        postgres_host="127.0.0.1",
        postgres_port=port,
        postgres_password=SecretStr(PASSWORD),
        redis_host="127.0.0.1",
        redis_port=port,
        redis_password=SecretStr(PASSWORD),
    )


def run_check(settings: Settings) -> InfrastructureStatus:
    async def run() -> InfrastructureStatus:
        services = Infrastructure(settings)
        try:
            return await services.check()
        finally:
            await services.close()

    return asyncio.run(run())


def test_refused_connections_are_reported_as_down(
    closed_port: int, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        result = run_check(settings_for(closed_port))

    assert result == InfrastructureStatus(postgres=False, redis=False)
    assert "PostgreSQL check failed" in caplog.text
    assert "Redis check failed" in caplog.text
    assert "TimeoutError" not in caplog.text  # The real cause is logged.
    assert PASSWORD not in caplog.text


def test_unresponsive_services_time_out(
    silent_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(infrastructure, "CHECK_TIMEOUT_SECONDS", 0.2)
    started = time.monotonic()
    result = run_check(settings_for(silent_port))

    assert result == InfrastructureStatus(postgres=False, redis=False)
    assert time.monotonic() - started < 2


def test_services_that_answer_are_reported_as_up(
    monkeypatch: pytest.MonkeyPatch, closed_port: int
) -> None:
    async def answer(_: Infrastructure) -> None:
        return None

    monkeypatch.setattr(Infrastructure, "_query_postgres", answer)
    monkeypatch.setattr(Infrastructure, "_ping_redis", answer)

    result = run_check(settings_for(closed_port))

    assert result == InfrastructureStatus(postgres=True, redis=True)
    assert result.all_up


def test_settings_do_not_reveal_passwords() -> None:
    assert PASSWORD not in repr(settings_for(1))
