"""Tests that every kind of error has the same shape and leaks nothing."""

import logging

import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app.errors import register_error_handling

ORIGIN = "http://frontend.example"


@pytest.fixture
def failing_client() -> TestClient:
    """A separate app, so routes that fail on purpose stay out of the real one."""
    app = FastAPI()
    register_error_handling(app)
    app.add_middleware(CORSMiddleware, allow_origins=[ORIGIN])

    @app.get("/crash")
    async def crash() -> None:
        raise RuntimeError("secret-internal-detail")

    @app.get("/items/{item_id}")
    async def item(item_id: int) -> int:
        return item_id

    return TestClient(app)


def test_unknown_path_returns_404(client: TestClient) -> None:
    response = client.get("/does-not-exist")

    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "not_found", "message": "Not Found", "details": []}
    }


def test_wrong_method_returns_405_and_keeps_headers(client: TestClient) -> None:
    response = client.post("/health")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"
    assert response.headers["allow"] == "GET"


def test_validation_error_names_the_field_but_not_the_value(
    failing_client: TestClient,
) -> None:
    response = failing_client.get("/items/rejected-value")
    error = response.json()["error"]

    assert response.status_code == 422
    assert error["code"] == "validation_error"
    assert [detail["field"] for detail in error["details"]] == ["path.item_id"]
    assert "rejected-value" not in response.text


def test_unhandled_error_is_logged_but_not_exposed(
    failing_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        response = failing_client.get("/crash", headers={"Origin": ORIGIN})

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "internal_server_error",
            "message": "An unexpected error occurred.",
            "details": [],
        }
    }
    # Without this header a browser would hide the error from the frontend.
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert "secret-internal-detail" in caplog.text
