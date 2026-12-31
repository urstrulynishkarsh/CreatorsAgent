"""Text generation by a real user in a temporary PostgreSQL database.

Skipped unless RUN_POSTGRES_TESTS=1. The model provider is imitated.
"""

import uuid

import httpx2
import pytest
from fastapi.testclient import TestClient

from app import main
from tests.llm import FakeProvider, llm_service
from tests.postgres import needs_postgres

pytestmark = needs_postgres


@pytest.mark.parametrize("path", ["generate", "stream"])
def test_no_database_connection_is_kept_while_the_model_works(
    api: TestClient, path: str
) -> None:
    fake = FakeProvider("ollama")
    pool = main.app.state.infrastructure.engine.pool
    in_use = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        in_use.append(pool.checkedout())
        return await fake(request)

    main.app.state.llm = llm_service("ollama", handler)
    login = {"email": f"{uuid.uuid4().hex}@example.com", "password": "correct horse 1"}
    api.post("/api/v1/auth/register", json=login)
    token = api.post("/api/v1/auth/login", json=login).json()["access_token"]
    response = api.post(
        f"/api/v1/llm/{path}",
        json={"prompt": "Hi"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert "Hello" in response.text
    assert in_use == [0]
