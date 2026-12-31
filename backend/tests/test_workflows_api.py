"""The workflow endpoints. Only the last tests need PostgreSQL."""

import asyncio
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from app import main
from app.agents.base.base_agent import AgentContext, AgentResult, AgentTask
from app.agents.executor import WorkflowExecutor
from app.agents.orchestration.checkpoint import create_serializer
from app.api import workflows as workflows_api
from app.config import Settings, get_settings
from app.dependencies import (
    get_infrastructure,
    get_session,
    get_workflows,
    require_authenticated_user,
)
from app.main import app
from app.services.rate_limit import RateLimit
from tests.conftest import FakeRedis
from tests.llm import llm_settings
from tests.postgres import needs_postgres
from tests.workflows import NO_SERVICES, FakeRunStore, make_agent, make_registry

URL = "/api/v1/workflows"
BODY = {"user_request": "Say hello", "task_type": "greet"}
SECRET = "postgresql://user:hunter2@host/db"


async def fail(task: AgentTask, context: AgentContext) -> AgentResult:
    raise RuntimeError(SECRET)


class FakeSession:
    async def close(self) -> None:
        return None


@pytest.fixture
def runs() -> FakeRunStore:
    return FakeRunStore()


@pytest.fixture
def guest(runs: FakeRunStore) -> Iterator[TestClient]:
    agents = [
        make_agent(),
        make_agent(name="asks", requires_approval=True),
        make_agent(fail, name="fails"),
    ]
    saver = InMemorySaver(serde=create_serializer())
    executor = WorkflowExecutor(make_registry(*agents), NO_SERVICES, saver, runs=runs)
    redis = FakeRedis()
    app.dependency_overrides |= {
        get_settings: lambda: llm_settings("ollama"),
        get_session: FakeSession,
        get_infrastructure: lambda: SimpleNamespace(redis=redis),
        get_workflows: lambda: executor,
    }
    with TestClient(app) as client:  # Keeps one event loop for background work.
        yield client
        client.portal.call(executor.close)
    app.dependency_overrides.clear()


@pytest.fixture
def client(guest: TestClient, runs: FakeRunStore) -> TestClient:
    log_in(runs.user_id)
    return guest


def log_in(user_id: uuid.UUID) -> None:
    user = SimpleNamespace(id=user_id)
    app.dependency_overrides[require_authenticated_user] = lambda: user


def follow(client: TestClient, workflow_id: str, **options: Any) -> dict[str, Any]:
    """Ask for the workflow until it does not run any more."""
    for _ in range(500):
        response = client.get(f"{URL}/{workflow_id}", **options)
        assert response.status_code == 200, response.text
        if response.json()["status"] != "running":
            return response.json()
        time.sleep(0.01)
    raise AssertionError("The workflow does not end")


def begin(client: TestClient, **values: str) -> dict[str, Any]:
    response = client.post(URL, json=BODY | values)
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "running"
    return follow(client, response.json()["workflow_id"])


def answer(client: TestClient, paused: dict[str, Any], approved: bool = True):
    body = {
        "approval_id": paused["approval_request"]["approval_id"],
        "approved": approved,
    }
    return client.post(f"{URL}/{paused['workflow_id']}/resume", json=body)


def test_a_workflow_is_started_and_followed(client: TestClient) -> None:
    result = begin(client)

    assert result["status"] == "succeeded"
    assert result["final_result"] == {"text": "Hello"}
    history = client.get(f"{URL}/{result['workflow_id']}/history")
    assert history.status_code == 200


def test_the_path_with_a_slash_works_too(client: TestClient) -> None:
    assert client.post(f"{URL}/", json=BODY).status_code == 202


@pytest.mark.parametrize(("approved", "status"), [(True, "succeeded"), (False, "cancelled")])
def test_a_creator_decides(client: TestClient, approved: bool, status: str) -> None:
    paused = begin(client, agent_name="asks")
    assert paused["status"] == "awaiting_approval"
    assert paused["approval_request"]["agent_name"] == "asks"

    response = answer(client, paused, approved)
    assert response.status_code == 202
    assert follow(client, paused["workflow_id"])["status"] == status
    assert answer(client, paused, approved).status_code == 409


def test_every_endpoint_needs_a_login(guest: TestClient) -> None:
    path = f"{URL}/{uuid.uuid4()}"
    decision = {"approval_id": "0", "approved": True}

    for response in (
        guest.post(URL, json=BODY),
        guest.get(path),
        guest.get(f"{path}/history"),
        guest.post(f"{path}/resume", json=decision),
    ):
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "unauthorized"


def test_another_users_workflow_looks_like_a_missing_one(
    client: TestClient, runs: FakeRunStore
) -> None:
    paused = begin(client, agent_name="asks")
    path = f"{URL}/{paused['workflow_id']}"
    decision = {"approval_id": paused["approval_request"]["approval_id"], "approved": True}

    log_in(uuid.uuid4())
    responses = [
        client.get(path),
        client.get(f"{path}/history"),
        client.post(f"{path}/resume", json=decision),
        client.get(f"{URL}/{uuid.uuid4()}"),
    ]
    assert [response.status_code for response in responses] == [404] * 4
    assert len({response.text for response in responses}) == 1

    log_in(runs.user_id)
    assert client.get(path).json() == paused


def test_a_profile_is_needed(client: TestClient) -> None:
    log_in(uuid.uuid4())
    response = client.post(URL, json=BODY)

    assert response.status_code == 404
    assert "profile" in response.json()["error"]["message"]


@pytest.mark.parametrize(
    "values",
    [
        {"user_id": str(uuid.uuid4())},
        {"creator_profile_id": str(uuid.uuid4())},
        {"user_request": ""},
        {"user_request": "a\x00b"},
        {"task_type": ""},
    ],
)
def test_invalid_requests_are_refused(client: TestClient, values: dict[str, Any]) -> None:
    assert client.post(URL, json=BODY | values).status_code == 422


def test_a_decision_must_say_what_it_is_about(client: TestClient) -> None:
    paused = begin(client, agent_name="asks")
    path = f"{URL}/{paused['workflow_id']}/resume"

    assert client.post(path, json={"approved": True}).status_code == 422
    other = {"approval_id": "0", "approved": True}
    assert client.post(path, json=other).status_code == 409
    assert follow(client, paused["workflow_id"]) == paused


def test_failures_do_not_reveal_internals(client: TestClient) -> None:
    result = begin(client, agent_name="fails")

    assert result["status"] == "failed"
    assert result["error"] == "The agent could not complete the task."
    history = client.get(f"{URL}/{result['workflow_id']}/history").text
    for text in (str(result), history):
        for detail in (SECRET, "hunter2", "RuntimeError", "Traceback", ".py"):
            assert detail not in text


def test_a_failed_database_does_not_reveal_internals(
    client: TestClient, runs: FakeRunStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_: object) -> None:
        raise psycopg.OperationalError(SECRET)

    monkeypatch.setattr(runs, "get_workflow", fail)
    response = client.get(f"{URL}/{uuid.uuid4()}")

    assert response.status_code == 503
    assert response.json()["error"] == {
        "code": "service_unavailable",
        "message": "Workflows are temporarily unavailable.",
        "details": [],
    }


def test_starting_is_limited(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    limit = RateLimit("workflow-test", attempts=2, window_seconds=60)
    monkeypatch.setattr(workflows_api, "START_PER_MINUTE", limit)

    codes = [client.post(URL, json=BODY).status_code for _ in range(3)]
    assert codes == [202, 202, 429]


# With PostgreSQL, real logins, and the executor that startup creates.


class Agent:
    """Holds up its workflow until the test lets it go on."""

    def __init__(self) -> None:
        self.starts = 0
        self.started = Event()
        self.may_finish = Event()

    async def __call__(self, task: AgentTask, context: AgentContext) -> AgentResult:
        self.starts += 1
        self.started.set()
        while not self.may_finish.is_set():
            await asyncio.sleep(0.01)
        return AgentResult(output={"text": "Hello"})


@pytest.fixture
def agent() -> Agent:
    return Agent()


@pytest.fixture
def server(
    agent: Agent,
    database: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    registry = make_registry(
        make_agent(agent), make_agent(agent, name="asks", requires_approval=True)
    )
    monkeypatch.setattr(main, "create_registry", lambda: registry)
    monkeypatch.setattr(main, "settings", database)
    with TestClient(main.app) as client:
        main.app.state.infrastructure.redis = FakeRedis()
        yield client


def log_in_for_real(server: TestClient) -> dict[str, Any]:
    login = {"email": f"{uuid.uuid4().hex}@example.com", "password": "correct horse 1"}
    server.post("/api/v1/auth/register", json=login)
    token = server.post("/api/v1/auth/login", json=login).json()["access_token"]
    options = {"headers": {"Authorization": f"Bearer {token}"}}
    created = server.post("/api/v1/creator/profile", json={"name": "Nia"}, **options)
    assert created.status_code == 201
    return options


@needs_postgres
def test_a_long_agent_does_not_hold_up_the_api(server: TestClient, agent: Agent) -> None:
    creator = log_in_for_real(server)
    began = time.monotonic()
    started = server.post(URL, json=BODY, **creator)
    assert started.status_code == 202
    path = f"{URL}/{started.json()['workflow_id']}"

    assert server.get("/health").status_code == 200
    assert server.get(path, **creator).json()["status"] == "running"
    assert time.monotonic() - began < 2

    # Until the agent starts, the steps before it use connections for a moment.
    assert agent.started.wait(timeout=5)
    pool = main.app.state.infrastructure.engine.pool
    in_use = []
    for _ in range(20):
        in_use.append(pool.checkedout())
        time.sleep(0.01)
    assert in_use == [0] * 20

    agent.may_finish.set()
    result = follow(server, started.json()["workflow_id"], **creator)
    assert result["final_result"] == {"text": "Hello"}
    events = server.get(f"{path}/history", **creator).json()
    assert [event["event_type"] for event in events] == [
        "plan",
        "select_agent",
        "run_agent",
        "finish",
    ]


@needs_postgres
def test_simultaneous_decisions_run_the_agent_once(
    server: TestClient, agent: Agent
) -> None:
    creator, stranger = log_in_for_real(server), log_in_for_real(server)
    started = server.post(URL, json=BODY | {"agent_name": "asks"}, **creator).json()
    paused = follow(server, started["workflow_id"], **creator)
    path = f"{URL}/{paused['workflow_id']}"
    decision = {"approval_id": paused["approval_request"]["approval_id"], "approved": True}

    assert server.get(path, **stranger).status_code == 404
    assert server.get(f"{path}/history", **stranger).status_code == 404
    refused = server.post(f"{path}/resume", json=decision, **stranger)
    assert refused.status_code == 404

    def approve(_: int) -> int:
        return server.post(f"{path}/resume", json=decision, **creator).status_code

    with ThreadPoolExecutor(10) as pool:
        codes = sorted(pool.map(approve, range(10)))
    agent.may_finish.set()

    assert codes == [202] + [409] * 9
    assert follow(server, paused["workflow_id"], **creator)["status"] == "succeeded"
    assert agent.starts == 1
