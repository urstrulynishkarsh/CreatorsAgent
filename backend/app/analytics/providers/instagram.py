"""A creator's own professional account, from the Instagram API with Instagram Login.

Insights of media are totals since the publication. There are none for a period.

The API's documentation contradicts itself about `caption` and `media_product_type`, and
not every metric exists for every media type. So what the API refuses is left out, and
the creator is told. Nothing is replaced by zero or by another metric.
"""

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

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

AUTHORIZATION_URL = "https://www.instagram.com/oauth/authorize"
CODE_URL = "https://api.instagram.com/oauth/access_token"
HOST = "https://graph.instagram.com"
API_VERSION = "v27.0"
API_URL = f"{HOST}/{API_VERSION}"

# Each needs a request of its own.
MAX_MEDIA = 40
MEDIA_PER_PAGE = 50
MAX_PAGES = 5
TITLE_LENGTH = 200
# How often to find out one by one which metrics a media type has.
MAX_PROBES = 3

BASIC_FIELDS = "id,media_type,permalink,timestamp"
ALL_FIELDS = f"{BASIC_FIELDS},media_product_type,caption"

# By our name, the API's name. The average watch time is left out, because its unit is
# not documented, and so are metrics that need Facebook Login.
METRICS = {
    "reach": "reach",
    "views": "views",
    "likes": "likes",
    "comments": "comments",
    "shares": "shares",
    "saves": "saved",
    "interactions": "total_interactions",
}

CONTENT_NAMES = {
    ContentType.REEL: "reels",
    ContentType.VIDEO: "videos",
    ContentType.CAROUSEL: "carousels",
    ContentType.POST: "posts",
}

LIMIT_CODES = {4, 17, 32, 613, 80002}
TEMPORARY_CODES = {1, 2}
TOKEN_CODE = 190
PERMISSION_CODES = {10, *range(200, 300)}


class InstagramAnalyticsProvider(AnalyticsProvider):
    platform = Platform.INSTAGRAM
    title = "Instagram"
    scopes = ("instagram_business_basic", "instagram_business_manage_insights")
    # Tokens last 60 days, and there is no other token to renew them with.
    refresh_early = timedelta(days=30)
    can_refresh_expired = False

    def authorization_url(self, state: str, redirect_uri: str) -> str:
        parameters = {
            "client_id": self._client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": ",".join(self.scopes),
            "state": state,
        }
        return f"{AUTHORIZATION_URL}?{urlencode(parameters)}"

    async def exchange_code(self, code: str, redirect_uri: str) -> Tokens:
        answer = await self._request(
            "POST",
            CODE_URL,
            _code_error,
            attempts=1,  # A code works only once.
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret.get_secret_value(),
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
                "code": code,
            },
        )
        # Documented as a list with one item, but it was a plain object before.
        first = answer["data"][0] if "data" in answer else answer
        granted = first["permissions"]
        scopes = granted.split(",") if isinstance(granted, str) else list(granted)
        scopes = [scope.strip() for scope in scopes]
        self._check_scopes(scopes)
        # That token lasts an hour. This one lasts 60 days.
        return await self._get_token(
            f"{HOST}/access_token",
            scopes,
            grant_type="ig_exchange_token",
            client_secret=self._client_secret.get_secret_value(),
            access_token=first["access_token"],
        )

    async def refresh(self, tokens: Tokens) -> Tokens:
        return await self._get_token(
            f"{HOST}/refresh_access_token",
            tokens.scopes,
            grant_type="ig_refresh_token",
            access_token=tokens.access_token.get_secret_value(),
        )

    async def revoke(self, tokens: Tokens) -> bool:
        # The documentation names no request for this.
        return False

    async def get_account(self, access_token: SecretStr) -> PlatformAccount:
        data = await self._get("me", access_token, fields="user_id,username,account_type")
        if str(data.get("account_type", "")).upper() == "PERSONAL":
            raise NotEligibleError(
                "Only professional Instagram accounts have insights. Switch to a"
                " business or creator account in Instagram's settings."
            )
        return PlatformAccount(id=str(data["user_id"]), username=data.get("username"))

    async def get_performance(
        self, access_token: SecretStr, account_id: str, period: Period
    ) -> Performance:
        retrieved_at = datetime.now(UTC)
        previous = period.before()
        media, limitations = await self._list_media(access_token, account_id, previous)
        media = [
            item
            for item in media
            if previous.start <= _published(item).date() <= period.end
        ]
        if len(media) > MAX_MEDIA:
            limitations.append(f"Only the latest {MAX_MEDIA} Instagram posts are included.")
            media = media[:MAX_MEDIA]

        insights = _Insights(self, access_token)
        content = [
            ContentPerformance(
                platform_content_id=str(item["id"]),
                content_type=_content_type(item),
                title=(item.get("caption") or "")[:TITLE_LENGTH] or None,
                url=item.get("permalink"),
                published_at=_published(item),
                total=await insights.get(item),
            )
            for item in media
        ]
        if content and insights.refused == len(content):
            raise MissingPermissionError
        return Performance(
            platform=self.platform,
            period=period,
            previous_period=previous,
            # To the hour, so that a repeated analysis replaces the measurement instead
            # of adding another one. The numbers can be two days old anyway.
            measured_at=retrieved_at.replace(minute=0, second=0, microsecond=0),
            retrieved_at=retrieved_at,
            content=content,
            limitations=[
                *limitations,
                *insights.limitations,
                "Instagram reports totals since each post was published, so older posts"
                " had more time to collect them. They can be up to two days old.",
            ],
        )

    async def _list_media(
        self, token: SecretStr, account_id: str, first: Period
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Return the posts since the start of the period, latest first."""
        fields, limitations = ALL_FIELDS, []
        media: list[dict[str, Any]] = []
        after: dict[str, str] = {}
        for _ in range(MAX_PAGES):
            options = {"limit": MEDIA_PER_PAGE, **after}
            path = f"{account_id}/media"
            try:
                page = await self._get(path, token, fields=fields, **options)
            except UnsupportedQueryError:
                if fields == BASIC_FIELDS:
                    raise
                fields = BASIC_FIELDS
                limitations.append("Instagram did not give the captions of posts.")
                page = await self._get(path, token, fields=fields, **options)
            items = page.get("data", [])
            media += items
            cursor = page.get("paging", {}).get("cursors", {}).get("after")
            if not items or not cursor or _published(items[-1]).date() < first.start:
                return media, limitations
            after = {"after": cursor}
        limitations.append("Older Instagram posts of this period are not included.")
        return media, limitations

    async def get_insights(
        self, token: SecretStr, media_id: str, names: list[str]
    ) -> Metrics:
        data = await self._get(
            f"{media_id}/insights",
            token,
            metric=",".join(METRICS[name] for name in names),
        )
        ours = {METRICS[name]: name for name in names}
        found: Metrics = {}
        for item in data.get("data", []):
            values = item.get("values") or [item.get("total_value") or {}]
            number = read_number(values[0].get("value"))
            if item.get("name") in ours and number is not None:
                found[ours[item["name"]]] = number
        return found

    async def _get_token(
        self, url: str, scopes: list[str], **parameters: str
    ) -> Tokens:
        # The documentation has only this form, with the secrets in the URL.
        data = await self._request("GET", url, _error, params=parameters)
        seconds = int(data["expires_in"])
        return Tokens(
            access_token=SecretStr(data["access_token"]),
            refresh_token=None,
            expires_at=datetime.now(UTC) + timedelta(seconds=seconds),
            scopes=scopes,
        )

    async def _get(self, path: str, token: SecretStr, **parameters: Any) -> dict[str, Any]:
        parameters["access_token"] = token.get_secret_value()
        return await self._request(
            "GET", f"{API_URL}/{path}", _error, params=parameters
        )


class _Insights:
    """Reads the insights of one account's posts, and learns which metrics they have."""

    def __init__(self, provider: InstagramAnalyticsProvider, token: SecretStr) -> None:
        self._provider = provider
        self._token = token
        self._names: dict[ContentType, list[str]] = {}
        self._probes: Counter[ContentType] = Counter()
        self._missing = 0
        # How many posts were refused because of a permission.
        self.refused = 0

    async def get(self, media: dict[str, Any]) -> Metrics:
        """Return nothing for a post without insights, such as one from before the
        account was professional."""
        try:
            found = await self._read(str(media["id"]), _content_type(media))
        except MissingPermissionError:
            self.refused += 1
            found = {}
        except UnsupportedQueryError:
            found = {}
        self._missing += not found
        return found

    @property
    def limitations(self) -> list[str]:
        found = [
            f"Instagram gave no {', '.join(missing)} for {CONTENT_NAMES[kind]}."
            for kind, names in self._names.items()
            if (missing := [name for name in METRICS if name not in names])
        ]
        if self._missing:
            found.append(f"Instagram posts without insights: {self._missing}.")
        return found

    async def _read(self, id: str, kind: ContentType) -> Metrics:
        known = self._names.get(kind)
        try:
            return await self._provider.get_insights(self._token, id, known or [*METRICS])
        except UnsupportedQueryError:
            # One unknown metric spoils the whole request.
            if known or self._probes[kind] == MAX_PROBES:
                raise
        self._probes[kind] += 1
        found: Metrics = {}
        supported = []
        for name in METRICS:
            try:
                found |= await self._provider.get_insights(self._token, id, [name])
                supported.append(name)
            except UnsupportedQueryError:
                continue
        if not supported:  # It is this post, and not the metrics.
            raise UnsupportedQueryError
        self._names[kind] = supported
        return found


def _content_type(media: dict[str, Any]) -> ContentType:
    if media.get("media_product_type") == "REELS":
        return ContentType.REEL
    if media.get("media_type") == "CAROUSEL_ALBUM":
        return ContentType.CAROUSEL
    if media.get("media_type") == "VIDEO":
        return ContentType.VIDEO
    return ContentType.POST


def _published(media: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(media["timestamp"]).astimezone(UTC)


def _code_error(response: httpx2.Response) -> AnalyticsError:
    """The errors of this address have another form than those of the API."""
    if response.status_code == 429 or response.status_code >= 500:
        return AnalyticsUnavailableError()
    if response.status_code == 400:
        return AccountNotConnectedError()
    return AnalyticsNotConfiguredError()


def _error(response: httpx2.Response) -> AnalyticsError:
    try:
        error = response.json()["error"]
        code, is_transient = error.get("code"), error.get("is_transient")
    except (ValueError, LookupError, TypeError, AttributeError):
        code, is_transient = None, False
    if code == TOKEN_CODE:
        return AuthorizationExpiredError()
    if code in LIMIT_CODES:
        # Counted over a day, so that waiting for some seconds does not help.
        return AnalyticsLimitError("Instagram's limit is reached. Try again later.")
    if code in PERMISSION_CODES:
        return MissingPermissionError()
    if (
        code in TEMPORARY_CODES
        or is_transient
        or response.status_code == 429
        or response.status_code >= 500
    ):
        return AnalyticsUnavailableError()
    if response.status_code == 401:
        return AuthorizationExpiredError()
    if response.status_code in (400, 404):
        return UnsupportedQueryError()
    return AnalyticsError()
