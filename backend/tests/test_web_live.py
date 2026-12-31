"""Calls the real Tavily API with the key in .env, or in an environment variable.

Skipped unless RUN_WEB_TESTS=1, because it uses one credit.
"""

import asyncio
import os
from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from app.config import Settings
from app.research.providers.tavily import TavilyProvider
from app.research.schemas import ResearchFindings, ResearchQuery

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_WEB_TESTS") != "1", reason="RUN_WEB_TESTS is not 1"
)


def test_recent_pages_are_found() -> None:
    since = datetime.now(UTC) - timedelta(days=30)
    query = ResearchQuery(searches=["new AI tools"], published_after=since)

    async def main() -> ResearchFindings:
        async with httpx2.AsyncClient(timeout=15) as client:
            key = Settings().tavily_api_key.get_secret_value()
            return await TavilyProvider(key, client).research(query)

    pages = asyncio.run(main()).sources
    assert pages
    assert all(page.title and page.domain and page.snippet for page in pages)
    assert not any("youtube.com" in page.url for page in pages)
