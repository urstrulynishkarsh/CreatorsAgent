"""Shared fixtures. Only tests that use `database`, which are optional, need a service."""

import asyncio
import atexit
import os
import shutil
import socket
import tempfile
import uuid
from collections.abc import Callable, Iterator
from typing import Any, Self

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

# Before the application reads its settings. No test may use real OAuth clients, not even
# if .env has some, and the results must not depend on them.
for name in ("GOOGLE", "INSTAGRAM"):
    os.environ[f"{name}_CLIENT_ID"] = os.environ[f"{name}_CLIENT_SECRET"] = ""

# Nor may one store files next to real ones, or use a real transcription service.
os.environ["MEDIA_PATH"] = tempfile.mkdtemp(prefix="creatoros-test-")
atexit.register(shutil.rmtree, os.environ["MEDIA_PATH"], ignore_errors=True)
for name in ("VISION_MODEL", "TRANSCRIPTION_MODEL", "TRANSCRIPTION_API_KEY"):
    os.environ[name] = ""

from app import main
from app.config import Settings, get_settings
from app.db.init import initialize_database
from app.dependencies import get_infrastructure
from app.main import app
from app.services.infrastructure import InfrastructureStatus
from tests.postgres import run_on_server


LIVE_TESTS = ("RUN_LLM_TESTS", "RUN_YOUTUBE_TESTS", "RUN_WEB_TESTS")


@pytest.fixture(autouse=True)
def no_internet(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make tests fail if they would use the keys in .env, except the live tests."""
    if any(os.environ.get(name) == "1" for name in LIVE_TESTS):
        return
    look_up = socket.getaddrinfo

    def only_local(host: Any, *args: Any, **options: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else host
        if name not in (None, "localhost", "127.0.0.1", "::1"):
            raise AssertionError(f"Tests must not connect to {name}")
        return look_up(host, *args, **options)

    monkeypatch.setattr(socket, "getaddrinfo", only_local)


class FakeInfrastructure:
    def __init__(self, postgres: bool, redis: bool) -> None:
        self.status = InfrastructureStatus(postgres=postgres, redis=redis)

    async def check(self) -> InfrastructureStatus:
        return self.status


class FakeRedis:
    """Imitates the commands that rate limiting and connecting accounts use."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.values: dict[str, str] = {}

    async def set(self, key: str, value: str, *, ex: int) -> None:
        assert ex > 0
        self.values[key] = value

    async def getdel(self, key: str) -> str | None:
        return self.values.pop(key, None)

    def pipeline(self, transaction: bool) -> "FakePipeline":
        assert transaction
        return FakePipeline(self.counts)

    async def aclose(self) -> None:
        return None


class FakePipeline:
    def __init__(self, counts: dict[str, int]) -> None:
        self.counts = counts
        self.results: list[Any] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    def set(self, key: str, value: int, *, ex: int, nx: bool) -> None:
        assert nx
        self.window = ex
        self.counts.setdefault(key, value)
        self.results.append(True)

    def incr(self, key: str) -> None:
        self.counts[key] += 1
        self.results.append(self.counts[key])

    def ttl(self, _: str) -> None:
        self.results.append(self.window)

    async def execute(self) -> list[Any]:
        return self.results


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def set_infrastructure() -> Iterator[Callable[..., None]]:
    """Choose which services appear to be up for the current test."""

    def use(*, postgres: bool, redis: bool) -> None:
        fake = FakeInfrastructure(postgres, redis)
        app.dependency_overrides[get_infrastructure] = lambda: fake

    yield use
    app.dependency_overrides.clear()


@pytest.fixture(scope="module")
def database() -> Iterator[Settings]:
    """A migrated, temporary database, selected through the usual settings."""
    server = Settings()
    name = f"creatoros_test_{uuid.uuid4().hex}"
    asyncio.run(run_on_server(server, f"CREATE DATABASE {name}"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("POSTGRES_DB", name)
        patch.setenv("APP_ENV", "test")
        patch.setenv("JWT_SECRET_KEY", uuid.uuid4().hex)
        patch.setenv("TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
        get_settings.cache_clear()
        try:
            initialize_database(get_settings())
            yield get_settings()
        finally:
            asyncio.run(run_on_server(server, f"DROP DATABASE {name} WITH (FORCE)"))
    get_settings.cache_clear()


@pytest.fixture
def api(database: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """The whole app with the temporary database. Only Redis is replaced."""
    monkeypatch.setattr(main, "settings", database)
    with TestClient(main.app) as client:
        main.app.state.infrastructure.redis = FakeRedis()
        yield client
