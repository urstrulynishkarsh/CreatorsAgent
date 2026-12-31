"""A creator's own channel, from the YouTube Analytics API v2 and the Data API v3.

All numbers come from the Analytics API. The Data API gives only titles and lists of
videos: its public counts are made at other times and by other rules, so they are not
used here.

`views` changed its meaning several times (see VIEW_CHANGES in ../analysis.py), and
`engagedViews` did not. The API's days are those of Pacific Time.
"""

from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx2
from pydantic import SecretStr

from app.analytics.base import AnalyticsProvider
from app.analytics.exceptions import (
    AccountNotConnectedError,
    AnalyticsError,
    AnalyticsLimitError,
    AnalyticsNotConfiguredError,
    AnalyticsUnavailableError,
    AuthorizationExpiredError,
    MissingPermissionError,
    NotEligibleError,
    UnsupportedQueryError,
)
from app.analytics.schemas import (
    ContentPerformance,
    Metrics,
    Performance,
    Period,
    PlatformAccount,
    Tokens,
    read_number,
)
from app.models.enums import ContentType, Platform
from app.research.providers.youtube import (
    QUOTA_REASONS,
    TEMPORARY_REASONS,
    error_reasons,
    is_daily_quota,
)

AUTHORIZATION_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOCATION_URL = "https://oauth2.googleapis.com/revoke"
ANALYTICS_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
DATA_URL = "https://youtube.googleapis.com/youtube/v3"

DAY_BOUNDARY = ZoneInfo("America/Los_Angeles")
# YouTube needs 48 to 72 hours to process a day.
PROCESSING_DAYS = 3
# Data by content type starts here.
FIRST_TYPED_DAY = date(2019, 1, 1)

# These bound the length of the prompt that uses the result.
LATEST_VIDEOS = 40
TOP_VIDEOS = 20
# Limits of the two APIs.
ROWS_PER_QUERY = 200
VIDEOS_PER_REQUEST = 50

# By our name, the API's name.
COUNTS = {
    "views": "views",
    "engaged_views": "engagedViews",
    "minutes_watched": "estimatedMinutesWatched",
    "likes": "likes",
    "comments": "comments",
    "shares": "shares",
    "subscribers_gained": "subscribersGained",
    "subscribers_lost": "subscribersLost",
}
ALL_METRICS = COUNTS | {
    "average_view_seconds": "averageViewDuration",
    "average_view_percentage": "averageViewPercentage",
}
# Without underscores and in capitals, because the API's spelling varies. We have no
# type for live streams, which are videos afterwards.
CONTENT_TYPES = {
    "SHORTS": ContentType.SHORT,
    "VIDEOONDEMAND": ContentType.VIDEO,
    "LIVESTREAM": ContentType.VIDEO,
    "STORY": ContentType.STORY,
}
SCOPE_REASONS = {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}
SETUP_REASONS = {"accessNotConfigured", "SERVICE_DISABLED"}


class YouTubeAnalyticsProvider(AnalyticsProvider):
    platform = Platform.YOUTUBE
    title = "YouTube"
    scopes = (
        # The numbers, without revenue, which has a scope of its own.
        "https://www.googleapis.com/auth/yt-analytics.readonly",
        # Which channel it is, and its videos.
        "https://www.googleapis.com/auth/youtube.readonly",
    )
    refresh_early = timedelta(minutes=5)
    can_refresh_expired = True

    def authorization_url(self, state: str, redirect_uri: str) -> str:
        parameters = {
            "client_id": self._client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(self.scopes),
            "state": state,
            # Both are needed to get a refresh token every time.
            "access_type": "offline",
            "prompt": "consent",
        }
        return f"{AUTHORIZATION_URL}?{urlencode(parameters)}"

    async def exchange_code(self, code: str, redirect_uri: str) -> Tokens:
        data = await self._get_tokens(
            AccountNotConnectedError,
            # Not repeated, because a code works only once.
            attempts=1,
            grant_type="authorization_code",
            code=code,
            redirect_uri=redirect_uri,
        )
        tokens = _tokens(data, refresh_token=None, scopes=[])
        self._check_scopes(tokens.scopes)
        if tokens.refresh_token is None:
            raise AccountNotConnectedError
        return tokens

    async def refresh(self, tokens: Tokens) -> Tokens:
        if tokens.refresh_token is None:
            raise AuthorizationExpiredError
        data = await self._get_tokens(
            AuthorizationExpiredError,
            grant_type="refresh_token",
            refresh_token=tokens.refresh_token.get_secret_value(),
        )
        # Usually without a new refresh token, since the old one stays valid.
        return _tokens(data, tokens.refresh_token, tokens.scopes)

    async def revoke(self, tokens: Tokens) -> bool:
        token = tokens.refresh_token or tokens.access_token
        try:
            await self._request(
                "POST",
                REVOCATION_URL,
                lambda _: AnalyticsError(),
                data={"token": token.get_secret_value()},
            )
        except AnalyticsError:
            return False
        return True

    async def get_account(self, access_token: SecretStr) -> PlatformAccount:
        channel = await self._get_channel(access_token)
        snippet = channel["snippet"]
        return PlatformAccount(
            id=channel["id"], username=snippet.get("customUrl") or snippet["title"]
        )

    async def get_performance(
        self, access_token: SecretStr, account_id: str, period: Period
    ) -> Performance:
        channel = await self._get_channel(access_token)
        if channel["id"] != account_id:
            # Never mix the numbers of two channels.
            raise AuthorizationExpiredError
        retrieved_at = datetime.now(UTC)
        whole = Period(start=period.before().start, end=period.end)
        by_day = {
            date.fromisoformat(row["day"]): _metrics(row, COUNTS)
            for row in await self._query(access_token, whole, COUNTS, "day")
        }
        today = retrieved_at.astimezone(DAY_BOUNDARY).date()
        # Days without any activity can be missing, so that the last row alone does not
        # show how far the data goes.
        complete = max([today - timedelta(days=PROCESSING_DAYS), *by_day])
        limitations = []
        if complete < period.start:
            raise NotEligibleError("YouTube has no data for this period yet.")
        if complete < period.end:
            period = Period(start=period.start, end=complete)
            limitations.append(
                f"YouTube's data ends on {complete}, so the period ends there too."
            )
        previous = period.before()
        by_day = {
            day: metrics
            for day, metrics in by_day.items()
            if previous.start <= day <= period.end
        }

        videos = await self._get_videos(access_token, channel, period)
        content: list[ContentPerformance] = []
        if videos:
            first_day = min(_published(video).date() for video in videos)
            # A day earlier, because of the time zones.
            lifetime = Period(
                start=min(first_day - timedelta(days=1), period.end), end=period.end
            )
            ids = [video["id"] for video in videos]
            current = await self._query_videos(access_token, period, ids)
            earlier = await self._query_videos(access_token, previous, ids)
            total = await self._query_videos(access_token, lifetime, ids)
            try:
                types = await self._get_types(access_token, lifetime, ids)
            except UnsupportedQueryError:
                types = {}
            if not types:
                limitations.append("YouTube did not say which videos are Shorts.")
            content = [
                ContentPerformance(
                    platform_content_id=video["id"],
                    content_type=types.get(video["id"]),
                    title=video["snippet"]["title"],
                    url=f"https://www.youtube.com/watch?v={video['id']}",
                    published_at=_published(video),
                    current=current.get(video["id"], {}),
                    previous=earlier.get(video["id"], {}),
                    total=total.get(video["id"], {}),
                )
                for video in videos
            ]
            unknown = sum(not item.total for item in content)
            if unknown:
                limitations.append(
                    f"YouTube reported nothing about {unknown} videos. It leaves out"
                    " those with little activity."
                )
        return Performance(
            platform=self.platform,
            period=period,
            previous_period=previous,
            measured_at=datetime.combine(
                period.end + timedelta(days=1), time(), DAY_BOUNDARY
            ),
            retrieved_at=retrieved_at,
            current=await self._query_channel(access_token, period),
            previous=await self._query_channel(access_token, previous),
            by_day=by_day,
            content=content,
            limitations=limitations,
        )

    async def find_titles(
        self, access_token: SecretStr, content_ids: list[str]
    ) -> dict[str, str]:
        videos = await self._list_videos(access_token, content_ids)
        return {video["id"]: video["snippet"]["title"] for video in videos}

    async def _get_channel(self, token: SecretStr) -> dict[str, Any]:
        data = await self._get(
            f"{DATA_URL}/channels", token, part="snippet,contentDetails", mine="true"
        )
        if not data.get("items"):
            raise NotEligibleError("This Google account has no YouTube channel.")
        return data["items"][0]

    async def _get_videos(
        self, token: SecretStr, channel: dict[str, Any], period: Period
    ) -> list[dict[str, Any]]:
        """Return the latest videos, and older ones that are still watched."""
        top = await self._query(
            token, period, {"views": "views"}, "video", limit=TOP_VIDEOS
        )
        try:
            uploads = await self._get(
                f"{DATA_URL}/playlistItems",
                token,
                part="contentDetails",
                playlistId=channel["contentDetails"]["relatedPlaylists"]["uploads"],
                maxResults=LATEST_VIDEOS,
            )
        except UnsupportedQueryError:  # A channel without videos has no such list.
            uploads = {}
        ids = [item["contentDetails"]["videoId"] for item in uploads.get("items", [])]
        ids += [row["video"] for row in top]
        videos = await self._list_videos(token, list(dict.fromkeys(ids)))
        return [
            video
            for video in videos
            if video.get("status", {}).get("privacyStatus") != "private"
            and video["snippet"].get("liveBroadcastContent") != "upcoming"
            and _published(video).date() <= period.end
        ]

    async def _list_videos(
        self, token: SecretStr, ids: list[str]
    ) -> list[dict[str, Any]]:
        """Those that were deleted are missing in the answer."""
        videos: list[dict[str, Any]] = []
        for start in range(0, len(ids), VIDEOS_PER_REQUEST):
            data = await self._get(
                f"{DATA_URL}/videos",
                token,
                part="snippet,status",
                id=",".join(ids[start : start + VIDEOS_PER_REQUEST]),
            )
            videos += data.get("items", [])
        return videos

    async def _query_channel(self, token: SecretStr, period: Period) -> Metrics:
        rows = await self._query(token, period, ALL_METRICS)
        return _metrics(rows[0], ALL_METRICS) if rows else {}

    async def _query_videos(
        self, token: SecretStr, period: Period, ids: list[str]
    ) -> dict[str, Metrics]:
        rows = await self._query(token, period, ALL_METRICS, "video", ids)
        return {row["video"]: _metrics(row, ALL_METRICS) for row in rows}

    async def _get_types(
        self, token: SecretStr, period: Period, ids: list[str]
    ) -> dict[str, ContentType]:
        if period.end < FIRST_TYPED_DAY:
            return {}
        period = Period(start=max(period.start, FIRST_TYPED_DAY), end=period.end)
        rows = await self._query(
            token, period, {"views": "views"}, "video,creatorContentType", ids
        )
        types: dict[str, ContentType] = {}
        # A video can have several. The one with the most views comes first.
        for row in rows:
            name = str(row["creatorContentType"]).replace("_", "").upper()
            if name in CONTENT_TYPES:
                types.setdefault(row["video"], CONTENT_TYPES[name])
        return types

    async def _query(
        self,
        token: SecretStr,
        period: Period,
        metrics: dict[str, str],
        dimensions: str = "",
        videos: list[str] | None = None,
        limit: int = ROWS_PER_QUERY,
    ) -> list[dict[str, Any]]:
        parameters: dict[str, Any] = {
            "ids": "channel==MINE",
            "startDate": period.start.isoformat(),
            "endDate": period.end.isoformat(),
            "metrics": ",".join(metrics.values()),
        }
        if dimensions:
            parameters["dimensions"] = dimensions
        if dimensions.startswith("video"):
            # Reports by video require both.
            parameters |= {"sort": "-views", "maxResults": limit}
        if videos:
            parameters["filters"] = "video==" + ",".join(videos)
        data = await self._get(ANALYTICS_URL, token, **parameters)
        # The order of the columns is only defined by the headers.
        names = [column["name"] for column in data.get("columnHeaders", [])]
        return [dict(zip(names, row, strict=True)) for row in data.get("rows") or []]

    async def _get(self, url: str, token: SecretStr, **parameters: Any) -> dict[str, Any]:
        return await self._request(
            "GET",
            url,
            _error,
            params=parameters,
            headers={"Authorization": f"Bearer {token.get_secret_value()}"},
        )

    async def _get_tokens(
        self, refused: type[AnalyticsError], attempts: int = 3, **parameters: str
    ) -> dict[str, Any]:
        def translate(response: httpx2.Response) -> AnalyticsError:
            if response.status_code == 429 or response.status_code >= 500:
                return AnalyticsUnavailableError()
            if _token_error(response) == "invalid_grant":
                return refused()
            return AnalyticsNotConfiguredError()

        secrets = {
            "client_id": self._client_id,
            "client_secret": self._client_secret.get_secret_value(),
        }
        return await self._request(
            "POST", TOKEN_URL, translate, attempts=attempts, data=secrets | parameters
        )


def _tokens(
    data: dict[str, Any], refresh_token: SecretStr | None, scopes: list[str]
) -> Tokens:
    if data.get("refresh_token"):
        refresh_token = SecretStr(data["refresh_token"])
    return Tokens(
        access_token=SecretStr(data["access_token"]),
        refresh_token=refresh_token,
        expires_at=datetime.now(UTC) + timedelta(seconds=int(data["expires_in"])),
        scopes=data["scope"].split() if data.get("scope") else scopes,
    )


def _metrics(row: dict[str, Any], names: dict[str, str]) -> Metrics:
    values = {ours: read_number(row.get(its)) for ours, its in names.items()}
    return {name: value for name, value in values.items() if value is not None}


def _published(video: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(video["snippet"]["publishedAt"])


def _token_error(response: httpx2.Response) -> str | None:
    try:
        return response.json().get("error")
    except (ValueError, AttributeError):
        return None


def _error(response: httpx2.Response) -> AnalyticsError:
    status = response.status_code
    reasons = error_reasons(response)
    if reasons & QUOTA_REASONS or is_daily_quota(response):
        return AnalyticsLimitError()
    if status == 429 or status >= 500 or reasons & TEMPORARY_REASONS:
        return AnalyticsUnavailableError()
    if "youtubeSignupRequired" in reasons:
        return NotEligibleError("This Google account has no YouTube channel.")
    if status == 401:
        return AuthorizationExpiredError()
    if reasons & SETUP_REASONS:
        return AnalyticsNotConfiguredError()
    if status == 403 or reasons & SCOPE_REASONS:
        return MissingPermissionError()
    if status in (400, 404):
        return UnsupportedQueryError()
    return AnalyticsError()
