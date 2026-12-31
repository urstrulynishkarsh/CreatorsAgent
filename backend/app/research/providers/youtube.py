"""Public videos and channels, from the YouTube Data API v3.

search.list has its own quota of 100 calls a day for the whole project. Everything else
costs 1 of 10,000 units, so competitors are looked up without searching.

YouTube's policies forbid calculating metrics from its data, so pass its counts on as
they are. They also forbid storing the data for more than 30 days: see
app/services/research_reports.py.
"""

import logging
from datetime import UTC, datetime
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

BASE_URL = "https://youtube.googleapis.com/youtube/v3"
HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}

# These bound the quota of one run, and the length of the prompt that uses the result.
MAX_SEARCHES = 3
RESULTS_PER_SEARCH = 10
MAX_COMPETITORS = 5
VIDEOS_PER_COMPETITOR = 5
MAX_TAGS = 8
# The most that videos.list accepts.
VIDEOS_PER_REQUEST = 50

QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded"}
TEMPORARY_REASONS = {"rateLimitExceeded", "userRateLimitExceeded"}


class YouTubeProvider(ResearchProvider):
    name = "youtube"
    title = "YouTube"

    def __init__(self, api_key: str, client: httpx2.AsyncClient) -> None:
        # In a header and not in the URL, because URLs end up in logs and errors.
        self._headers = {"X-Goog-Api-Key": api_key}
        self._client = client

    async def research(self, query: ResearchQuery) -> ResearchFindings:
        # By video, the first search that found it.
        found: dict[str, str] = {}
        for text in query.searches[:MAX_SEARCHES]:
            for id in await self._search(text, query):
                found.setdefault(id, text)

        channels: list[Source] = []
        competitors: list[str] = []
        their_videos: list[str] = []
        for competitor in query.competitors:
            lookup = _channel_lookup(competitor, query.platforms)
            if lookup is None:
                continue
            if len(competitors) == MAX_COMPETITORS:
                break
            channel = await self._get_channel(lookup)
            if channel is None:
                continue
            competitors.append(competitor)
            channels.append(_channel(channel))
            their_videos += await self._latest_videos(channel)

        # Without duplicates, in the order in which they were found.
        ids = list(dict.fromkeys([*found, *their_videos]))
        videos = await self._get_videos(ids, set(their_videos), found)
        return ResearchFindings(
            sources=[*channels, *videos], competitors_found=competitors
        )

    async def _search(self, text: str, query: ResearchQuery) -> list[str]:
        parameters = {
            "part": "snippet",
            "type": "video",
            "q": text,
            "order": "relevance",
            "publishedAfter": query.published_after.astimezone(UTC).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "maxResults": RESULTS_PER_SEARCH,
        }
        # YouTube expects only the language, without a region.
        language = (query.language or "").split("-")[0].lower()
        if len(language) == 2:
            parameters["relevanceLanguage"] = language
        return [
            item["id"]["videoId"] for item in await self._get("search", **parameters)
        ]

    async def _get_channel(self, lookup: dict[str, str]) -> dict[str, Any] | None:
        items = await self._get(
            "channels", part="snippet,statistics,contentDetails", **lookup
        )
        return items[0] if items else None

    async def _latest_videos(self, channel: dict[str, Any]) -> list[str]:
        items = await self._get(
            "playlistItems",
            part="contentDetails",
            playlistId=channel["contentDetails"]["relatedPlaylists"]["uploads"],
            maxResults=VIDEOS_PER_COMPETITOR,
        )
        return [item["contentDetails"]["videoId"] for item in items]

    async def _get_videos(
        self, ids: list[str], competitors: set[str], searches: dict[str, str]
    ) -> list[Source]:
        videos: list[Source] = []
        for start in range(0, len(ids), VIDEOS_PER_REQUEST):
            items = await self._get(
                "videos",
                part="snippet,statistics,contentDetails",
                id=",".join(ids[start : start + VIDEOS_PER_REQUEST]),
            )
            # Videos that were deleted or made private meanwhile are missing.
            videos += [
                _video(item, item["id"] in competitors, searches.get(item["id"]))
                for item in items
            ]
        return videos

    async def _get(self, method: str, **parameters: Any) -> list[dict[str, Any]]:
        """Return the items of the answer. What does not exist has none."""
        try:
            response = await self._client.get(
                f"{BASE_URL}/{method}", params=parameters, headers=self._headers
            )
            if response.status_code == 404:
                return []
            if not response.is_success:
                raise _error(method, response)
            return response.json().get("items", [])
        except (httpx2.TransportError, ValueError) as error:  # Or not JSON.
            logger.warning(
                "YouTube request failed",
                extra={"method": method, "error": type(error).__name__},
            )
            raise ResearchUnavailableError from error


def _channel_lookup(competitor: str, platforms: list[str]) -> dict[str, str] | None:
    """Return the parameter of channels.list that finds the channel.

    None if it cannot be on YouTube, or only a search could find it.
    """
    if "://" not in competitor:
        # The same handle can belong to someone else on another platform.
        if platforms and "youtube" not in platforms:
            return None
        return {"forHandle": "@" + competitor.removeprefix("@")}
    url = urlsplit(competitor)
    if url.hostname not in HOSTS:
        return None
    first, _, rest = url.path.strip("/").partition("/")
    second = rest.partition("/")[0]
    if first.startswith("@"):
        return {"forHandle": first}
    if first == "channel" and second:
        return {"id": second}
    if first == "user" and second:
        return {"forUsername": second}
    return None


def _channel(item: dict[str, Any]) -> Source:
    return Source(
        provider=YouTubeProvider.name,
        kind="channel",
        url=f"https://www.youtube.com/channel/{item['id']}",
        title=item["snippet"]["title"],
        author=item["snippet"]["title"],
        is_competitor=True,
        retrieved_at=datetime.now(UTC),
        statistics=_counts(
            item, views="viewCount", subscribers="subscriberCount", videos="videoCount"
        ),
    )


def _video(
    item: dict[str, Any], is_competitor: bool, search: str | None
) -> Source:
    snippet = item["snippet"]
    return Source(
        provider=YouTubeProvider.name,
        kind="video",
        url=f"https://www.youtube.com/watch?v={item['id']}",
        title=snippet["title"],
        author=snippet["channelTitle"],
        search=search,
        is_competitor=is_competitor,
        published_at=snippet["publishedAt"],
        retrieved_at=datetime.now(UTC),
        duration=item.get("contentDetails", {}).get("duration"),
        tags=snippet.get("tags", [])[:MAX_TAGS],
        statistics=_counts(
            item, views="viewCount", likes="likeCount", comments="commentCount"
        ),
    )


def _counts(item: dict[str, Any], **names: str) -> dict[str, int]:
    """YouTube sends counts as text, and leaves out those that the owner hides."""
    statistics = item.get("statistics", {})
    return {ours: int(statistics[its]) for ours, its in names.items() if its in statistics}


def _error(method: str, response: httpx2.Response) -> ResearchError:
    """Choose our error. YouTube's own message is not used, as it can repeat the query."""
    status = response.status_code
    reasons = error_reasons(response)
    logger.warning(
        "YouTube refused a request",
        extra={"method": method, "provider_status": status, "reasons": sorted(reasons)},
    )
    if reasons & QUOTA_REASONS or is_daily_quota(response):
        return ResearchLimitError()
    if status == 429 or status >= 500 or reasons & TEMPORARY_REASONS:
        return ResearchUnavailableError()
    # A wrong key is answered with 400, like an invalid request.
    if status in (401, 403) or "API_KEY_INVALID" in reasons:
        return ResearchNotConfiguredError()
    return ResearchError()


def is_daily_quota(response: httpx2.Response) -> bool:
    """Quotas for a day and for a minute can both be answered with 429.

    Only the unit tells them apart, such as "1/d/{project}".
    """
    try:
        details = response.json()["error"].get("details", [])
        units = [item.get("metadata", {}).get("quota_unit", "") for item in details]
        return any("/d/" in unit for unit in units)
    except (ValueError, LookupError, TypeError, AttributeError):
        return False


def error_reasons(response: httpx2.Response) -> set[str]:
    """Google's names for what went wrong, in the forms that its APIs use."""
    try:
        error = response.json()["error"]
        items = [*error.get("errors", []), *error.get("details", [])]
        return {item["reason"] for item in items if "reason" in item}
    except (ValueError, LookupError, TypeError, AttributeError):
        return set()
