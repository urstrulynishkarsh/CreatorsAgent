"""Tests of sessions, database failures, and setup, without a database."""

import asyncio
import logging
import socket

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.config import Settings
from app.db import init
from app.dependencies import SessionDep, get_infrastructure
from app.errors import register_error_handling
from app.main import app as real_app
from app.services.infrastructure import Infrastructure

PASSWORD = "secret-password"


@pytest.fixture
def unreachable() -> Settings:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
    return Settings(
        postgres_host="127.0.0.1",
        postgres_port=port,
        postgres_password=SecretStr(PASSWORD),
    )


@pytest.fixture
def database_client(unreachable: Settings) -> TestClient:
    app = FastAPI()
    register_error_handling(app)
    app.dependency_overrides[get_infrastructure] = lambda: Infrastructure(unreachable)

    @app.get("/query")
    async def query(session: SessionDep) -> None:
        await session.execute(text("SELECT 1"))

    @app.get("/pool-exhausted")
    async def pool_exhausted() -> None:
        raise PoolTimeoutError("internal pool detail")

    return TestClient(app)


@pytest.mark.parametrize("path", ["/query", "/pool-exhausted"])
def test_unavailable_database_returns_503_without_details(
    database_client: TestClient, caplog: pytest.LogCaptureFixture, path: str
) -> None:
    with caplog.at_level(logging.ERROR):
        response = database_client.get(path)

    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "service_unavailable",
            "message": "The database is temporarily unavailable.",
            "details": [],
        }
    }
    assert "Database unavailable" in caplog.text
    assert PASSWORD not in caplog.text


def test_session_is_closed_after_the_request(unreachable: Settings) -> None:
    closed = []

    class Session:
        async def __aenter__(self) -> "Session":
            return self

        async def __aexit__(self, *_: object) -> None:
            closed.append(True)

    infrastructure = Infrastructure(unreachable)
    infrastructure.session_factory = Session
    app = FastAPI()
    app.dependency_overrides[get_infrastructure] = lambda: infrastructure

    @app.get("/")
    async def use(session: SessionDep) -> bool:
        return isinstance(session, Session) and not closed

    assert TestClient(app).get("/").json() is True
    assert closed == [True]


def test_query_values_are_left_out_of_errors(unreachable: Settings) -> None:
    engine = Infrastructure(unreachable).engine.sync_engine

    assert engine.hide_parameters
    error = DBAPIError(
        "INSERT", {"email": "private@example.com"}, Exception(), hide_parameters=True
    )
    assert "private@example.com" not in str(error)


def test_startup_does_not_need_or_change_the_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise AssertionError("Startup must not run migrations or connect")

    monkeypatch.setattr("alembic.command.upgrade", fail)
    monkeypatch.setattr("psycopg.AsyncConnection.connect", fail)

    with TestClient(real_app) as client:  # Runs lifespan.
        assert client.get("/health").status_code == 200


def test_init_explains_when_the_database_is_unreachable(
    unreachable: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    upgrades = []
    monkeypatch.setattr(init.command, "upgrade", lambda *args: upgrades.append(args))

    with pytest.raises(init.DatabaseNotReady, match="Cannot connect") as error:
        init.initialize_database(unreachable)

    assert PASSWORD not in str(error.value)
    assert upgrades == []


@pytest.mark.parametrize("installed", [True, False])
def test_init_requires_pgvector(
    unreachable: Settings, monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    class Connection:
        async def __aenter__(self) -> "Connection":
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def scalar(self, _: object) -> int | None:
            return 1 if installed else None

    class Engine:
        def connect(self) -> Connection:
            return Connection()

        async def dispose(self) -> None:
            return None

    monkeypatch.setattr(init, "create_engine", lambda *_, **__: Engine())

    if installed:
        asyncio.run(init.check_database(unreachable))
    else:
        with pytest.raises(init.DatabaseNotReady, match="pgvector"):
            asyncio.run(init.check_database(unreachable))
