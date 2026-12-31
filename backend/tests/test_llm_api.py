"""The language model endpoints, without a database and with an imitated provider."""

import json
import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api import llm as llm_api
from app.config import get_settings
from app.dependencies import (
    get_infrastructure,
    get_llm,
    get_session,
    require_authenticated_user,
)
from app.main import app
from app.services.rate_limit import RateLimit
from tests.conftest import FakeRedis
from tests.llm import (
    KEY,
    MODEL,
    SCHEMA,
    FakeProvider,
    failure,
    llm_service,
    llm_settings,
)

URL = "/api/v1/llm"
ENDPOINTS = [
    ("GET", "/health", None),
    ("GET", "/models", None),
    ("POST", "/generate", {"prompt": "Hi"}),
    ("POST", "/generate-json", {"prompt": "Hi", "json_schema": SCHEMA}),
    ("POST", "/stream", {"prompt": "Hi"}),
]


class FakeSession:
    async def close(self) -> None:
        return None


@pytest.fixture
def fake() -> FakeProvider:
    return FakeProvider("openai")


@pytest.fixture
def guest(fake: FakeProvider) -> Iterator[TestClient]:
    service = llm_service("openai", fake, llm_max_retries=0)
    redis = FakeRedis()
    app.dependency_overrides |= {
        get_settings: lambda: llm_settings("openai"),
        get_session: FakeSession,
        get_infrastructure: lambda: SimpleNamespace(redis=redis),
        get_llm: lambda: service,
    }
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def api(guest: TestClient) -> TestClient:
    """A logged-in client."""
    user = SimpleNamespace(id=uuid.uuid4())
    app.dependency_overrides[require_authenticated_user] = lambda: user
    return guest


def post(api: TestClient, path: str, **body: Any):
    return api.post(f"{URL}{path}", json={"prompt": "Hi"} | body)


def events(text: str) -> list[tuple[str, dict[str, Any]]]:
    parsed = []
    for event in text.strip().split("\n\n"):
        name, data = event.split("\n")
        parsed.append(
            (name.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
        )
    return parsed


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
def test_every_endpoint_requires_login(
    guest: TestClient, fake: FakeProvider, method: str, path: str, body: Any
) -> None:
    for headers in ({}, {"Authorization": "Bearer invalid"}):
        response = guest.request(method, URL + path, json=body, headers=headers)
        assert response.status_code == 401
    assert fake.requests == []


def test_no_endpoint_is_missing_from_the_login_test() -> None:
    paths = app.openapi()["paths"]
    found = {path for path in paths if path.startswith(f"{URL}/")}
    assert found == {URL + path for _, path, _ in ENDPOINTS}


def test_generate(api: TestClient) -> None:
    response = post(api, "/generate", system_prompt="Be brief", temperature=0.5)

    assert response.status_code == 200
    body = response.json()
    assert (body["text"], body["provider"]) == ("Hello there", "openai")
    assert body["usage"]["total_tokens"] == 15
    assert body["estimated_cost_usd"] is None


def test_generate_json(api: TestClient, fake: FakeProvider) -> None:
    fake.text = '{"title": "Dal"}'
    response = post(api, "/generate-json", json_schema=SCHEMA)
    assert response.status_code == 200
    assert response.json()["data"] == {"title": "Dal"}

    fake.text = "I would rather not"
    response = post(api, "/generate-json", json_schema=SCHEMA)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "bad_gateway"
    assert "rather not" not in response.text


def test_stream(api: TestClient) -> None:
    response = post(api, "/stream")

    assert response.headers["content-type"].startswith("text/event-stream")
    *chunks, (last, details) = events(response.text)
    assert chunks == [("chunk", {"text": "Hello"}), ("chunk", {"text": " there"})]
    assert last == "done"
    assert (details["finish_reason"], details["usage"]["total_tokens"]) == ("stop", 15)
    assert "text" not in details


def test_stream_failures_before_and_after_the_first_piece(
    api: TestClient, fake: FakeProvider
) -> None:
    fake.replies = [failure(500)]
    response = post(api, "/stream")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"

    piece = fake._answer("Hel", last=False, stream=True)
    fake.replies = [fake.stream_reply(piece, {"error": {"message": "PROVIDER DETAIL"}})]
    response = post(api, "/stream")
    assert response.status_code == 200
    assert "PROVIDER DETAIL" not in response.text
    assert [name for name, _ in events(response.text)] == ["chunk", "error"]
    assert events(response.text)[1][1]["code"] == "service_unavailable"


def test_models_and_health(api: TestClient, fake: FakeProvider) -> None:
    response = api.get(f"{URL}/models")
    assert response.json() == {
        "provider": "openai",
        "default_model": MODEL,
        "models": [
            {"name": "another-model", "allowed": False},
            {"name": MODEL, "allowed": True},
        ],
    }
    health = api.get(f"{URL}/health").json()
    assert (health["available"], health["model_available"]) == (True, True)

    fake.replies = [failure(401)]
    response = api.get(f"{URL}/health")
    assert response.status_code == 200
    assert response.json()["available"] is False


@pytest.mark.parametrize(
    ("status", "expected"),
    [(400, 400), (401, 503), (404, 503), (429, 503), (500, 503)],
)
def test_provider_failures_reveal_nothing(
    api: TestClient, fake: FakeProvider, status: int, expected: int
) -> None:
    fake.replies = [failure(status)]
    response = post(api, "/generate")

    assert response.status_code == expected
    assert set(response.json()["error"]) == {"code", "message", "details"}
    for text in ("PROVIDER DETAIL", KEY, "api.openai.com", "Traceback"):
        assert text not in response.text


@pytest.mark.parametrize(
    "change",
    [
        {"prompt": ""},
        {"prompt": "x" * 50_001},
        {"system_prompt": "x" * 10_001},
        {"temperature": 2.1},
        {"max_output_tokens": 0},
        {"model": "../../secret model"},
        {"provider": "ollama"},
        {"base_url": "http://169.254.169.254"},
        {"timeout_seconds": 1},
    ],
    ids=lambda change: str(change)[:40],
)
def test_invalid_input_is_refused(
    api: TestClient, fake: FakeProvider, change: dict[str, Any]
) -> None:
    for path in ("/generate", "/stream"):
        assert post(api, path, **change).status_code == 422
    assert fake.requests == []


def test_a_model_that_is_not_allowed_is_refused(
    api: TestClient, fake: FakeProvider
) -> None:
    assert post(api, "/generate", model="another-model").status_code == 400
    assert fake.requests == []


def test_a_huge_body_is_refused(api: TestClient, fake: FakeProvider) -> None:
    response = post(api, "/generate", note="x" * llm_api.MAX_BODY_BYTES)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "content_too_large"
    assert fake.requests == []


@pytest.mark.parametrize("name", ["GENERATE_PER_MINUTE", "GENERATE_PER_DAY"])
def test_generation_is_limited_for_each_user(
    api: TestClient, fake: FakeProvider, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    limit = RateLimit(name, attempts=2, window_seconds=60)
    monkeypatch.setattr(llm_api, name, limit)

    # All three endpoints share the limit.
    assert post(api, "/generate").status_code == 200
    assert post(api, "/stream").status_code == 200
    response = post(api, "/generate-json", json_schema=SCHEMA)
    assert response.status_code == 429
    assert response.headers["retry-after"] == "60"
    assert len(fake.requests) == 2

    other = SimpleNamespace(id=uuid.uuid4())
    app.dependency_overrides[require_authenticated_user] = lambda: other
    assert post(api, "/generate").status_code == 200


def test_health_and_models_are_limited(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = RateLimit("info", attempts=1, window_seconds=60)
    monkeypatch.setattr(llm_api, "INFO_PER_MINUTE", limit)
    assert api.get(f"{URL}/health").status_code == 200
    assert api.get(f"{URL}/models").status_code == 429
