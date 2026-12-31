"""Calls the provider that is configured in .env, or in environment variables.

Skipped unless RUN_LLM_TESTS=1, because hosted providers charge for it.
"""

import asyncio
import os
from collections.abc import Awaitable, Callable

import pytest

from app.config import Settings
from app.llm.services.llm_service import LLMService
from tests.llm import SCHEMA

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LLM_TESTS") != "1", reason="RUN_LLM_TESTS is not 1"
)

PROMPT = "Suggest a short title for a video about lentil soup."


def run(work: Callable[[LLMService], Awaitable[None]]) -> None:
    async def main() -> None:
        service = LLMService(Settings())
        try:
            await work(service)
        finally:
            await service.close()

    asyncio.run(main())


def test_health_and_models() -> None:
    async def work(service: LLMService) -> None:
        health = await service.check_provider_health()
        assert health.available, health.message
        assert health.model_available
        assert await service.list_models()

    run(work)


def test_text() -> None:
    async def work(service: LLMService) -> None:
        response = await service.generate_text(PROMPT)
        assert response.text
        assert response.finish_reason

    run(work)


def test_json() -> None:
    async def work(service: LLMService) -> None:
        data, _ = await service.generate_json(PROMPT + " Answer as JSON.", SCHEMA)
        assert data["title"]

    run(work)


def test_stream() -> None:
    async def work(service: LLMService) -> None:
        chunks = [chunk async for chunk in await service.generate_stream(PROMPT)]
        text = "".join(chunk.text for chunk in chunks)
        assert text and text == chunks[-1].final.text

    run(work)
