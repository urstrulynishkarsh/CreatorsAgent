"""Calls the real YouTube Data API with the key in .env, or in an environment variable.

Skipped unless RUN_YOUTUBE_TESTS=1, because it uses one of the project's 100 daily searches.
"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.research.schemas import ResearchFindings, ResearchQuery
from app.research.service import ResearchService

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_YOUTUBE_TESTS") != "1", reason="RUN_YOUTUBE_TESTS is not 1"
)


def test_recent_videos_and_a_channel_are_found() -> None:
    since = datetime.now(UTC) - timedelta(days=30)
    query = ResearchQuery(
        searches=["ai tools"],
        competitors=["@GoogleDevelopers"],
        language="en",
        published_after=since,
    )

    async def main() -> ResearchFindings:
        service = ResearchService(Settings(), SimpleNamespace(redis=None))
        try:
            return await service.research(query)
        finally:
            await service.close()

    findings = asyncio.run(main())
    assert findings.competitors_found == ["@GoogleDevelopers"]
    assert any(source.kind == "channel" for source in findings.sources)
    searched = [source for source in findings.sources if not source.is_competitor]
    assert searched
    assert all(source.published_at >= since for source in searched)
    assert any("views" in source.statistics for source in searched)
