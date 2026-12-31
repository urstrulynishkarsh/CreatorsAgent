"""Public web pages, from the Tavily Search API.

YouTube's pages are left out: its policies forbid getting its data in any other way than
through its own API. Tavily may use the searches to train models, so they must not
contain anything private.
"""

import logging
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx2

from app.research.base import ResearchProvider
from app.research.exceptions import (
    ResearchError,
    ResearchLimitError,
    ResearchNotConfiguredError,
    ResearchUnavailableError,
)
from app.research.schemas import ResearchFindings, ResearchQuery, Source

logger = logging.getLogger(__name__)

URL = "https://api.tavily.com/search"

# These bound the cost of one run, and the length of the prompt that uses the result.
MAX_SEARCHES = 3
RESULTS_PER_SEARCH = 5
MAX_SNIPPET_LENGTH = 600

EXCLUDED_DOMAINS = ["youtube.com", "youtu.be", "youtube-nocookie.com"]

# Tavily's own codes: the limit of the key or plan, and of pay-as-you-go.
LIMIT_STATUSES = {432, 433}
# Too many requests, and no capacity at the moment.
TEMPORARY_STATUSES = {429, 434}


class TavilyProvider(ResearchProvider):
    name = "tavily"
    title = "Web"

    def __init__(self, api_key: str, client: httpx2.AsyncClient) -> None:
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._client = client

    async def research(self, query: ResearchQuery) -> ResearchFindings:
        # By URL, so that a page that several searches find is returned once.
        pages: dict[str, Source] = {}
        for text in query.searches[:MAX_SEARCHES]:
            for item in await self._search(text, query):
                page = _page(item, text)
                if page is not None:
                    pages.setdefault(page.url, page)
        return ResearchFindings(sources=list(pages.values()))

    async def _search(self, text: str, query: ResearchQuery) -> list[dict[str, Any]]:
        body = {
            "query": text,
            "search_depth": "basic",  # One credit.
            "chunks_per_source": 1,
            "max_results": RESULTS_PER_SEARCH,
            "start_date": query.published_after.astimezone(UTC).date().isoformat(),
            "include_published_date": True,
            "exclude_domains": EXCLUDED_DOMAINS,
            # Only what was found, and no text that a model wrote about it.
            "include_answer": False,
        }
        try:
            response = await self._client.post(URL, json=body, headers=self._headers)
            if not response.is_success:
                raise _error(response)
            return response.json()["results"]
        except (httpx2.TransportError, ValueError) as error:  # Or not JSON.
            logger.warning(
                "Tavily request failed", extra={"error": type(error).__name__}
            )
            raise ResearchUnavailableError from error


def _page(item: dict[str, Any], search: str) -> Source | None:
    """Return None for what cannot be cited, or must not come from here."""
    try:
        url = urlsplit(item["url"])
        host = url.hostname
    except ValueError:
        return None
    if url.scheme not in ("http", "https") or not host or not item.get("title"):
        return None
    if any(host == name or host.endswith(f".{name}") for name in EXCLUDED_DOMAINS):
        return None
    return Source(
        provider=TavilyProvider.name,
        kind="page",
        url=item["url"],
        title=item["title"],
        domain=host.removeprefix("www."),
        snippet=(item.get("content") or "")[:MAX_SNIPPET_LENGTH] or None,
        search=search,
        published_at=_date(item.get("published_date")),
        retrieved_at=datetime.now(UTC),
    )


def _date(text: str | None) -> datetime | None:
    """Read "Tue, 11 Mar 2025 17:00:00 GMT" or ISO 8601. Never guess."""
    for parse in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            date = parse(text or "")
        except ValueError:
            continue
        return date if date.tzinfo else date.replace(tzinfo=UTC)
    return None


def _error(response: httpx2.Response) -> ResearchError:
    """Choose our error. Tavily's own message is not used, as it can repeat the query."""
    status = response.status_code
    logger.warning("Tavily refused a request", extra={"provider_status": status})
    if status in LIMIT_STATUSES:
        return ResearchLimitError()
    if status in TEMPORARY_STATUSES or status >= 500:
        return ResearchUnavailableError()
    if status in (401, 403):
        return ResearchNotConfiguredError()
    return ResearchError()
