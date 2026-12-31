"""Imitates the APIs behind connected accounts: Google's, YouTube's, and Instagram's.

Only the network is replaced. The tokens here are the only ones that the fakes accept.
"""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs

import httpx2
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.analytics.providers.youtube import DAY_BOUNDARY
from app.analytics.service import AnalyticsService
from app.config import Settings

CLIENT_SECRET = "client-secret-that-must-stay-secret"
CODE = "authorization-code-that-must-stay-secret"
SECRETS = (CLIENT_SECRET, CODE, "ACCESS-TOKEN", "REFRESH-TOKEN")
# What YouTube has processed. It is three days behind.
TODAY = datetime.now(UTC).astimezone(DAY_BOUNDARY).date()
LAST_DAY = TODAY - timedelta(days=3)

GOOGLE_SCOPES = (
    "https://www.googleapis.com/auth/yt-analytics.readonly"
    " https://www.googleapis.com/auth/youtube.readonly"
)

Failure = httpx2.Response | Exception


def google_error(status: int, reason: str) -> httpx2.Response:
    error = {"code": status, "message": "GOOGLE DETAIL", "errors": [{"reason": reason}]}
    return httpx2.Response(status, json={"error": error})


def meta_error(code: int, status: int = 400) -> httpx2.Response:
    error = {"message": "META DETAIL", "type": "OAuthException", "code": code}
    return httpx2.Response(status, json={"error": error})


class FakePlatform:
    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        # By the last part of the path. Used first, one for each request.
        self.failures: dict[str, list[Failure]] = {}
        self.is_revoked = False
        # Each renewal makes the older tokens invalid.
        self.generation = 1

    @property
    def access_token(self) -> str:
        return f"ACCESS-TOKEN-{self.generation}"

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        name = request.url.path.rpartition("/")[2]
        if self.failures.get(name):
            failure = self.failures[name].pop(0)
            if isinstance(failure, Exception):
                raise failure
            return failure
        return self.answer(name, request)

    def answer(self, name: str, request: httpx2.Request) -> httpx2.Response:
        raise NotImplementedError

    def calls(self, name: str) -> list[dict[str, str]]:
        return [
            dict(request.url.params)
            for request in self.requests
            if request.url.path.endswith(f"/{name}")
        ]


class FakeGoogle(FakePlatform):
    """One channel with three videos, which has values for the last 60 days.

    v1 is an old video that loses viewers, v2 an old Short that gains some, and v3 is
    new and has no values yet.
    """

    def __init__(self) -> None:
        super().__init__()
        self.scopes = GOOGLE_SCOPES
        self.gives_refresh_token = True
        self.channel: str | None = "UC1"
        self.published = {
            "v1": TODAY - timedelta(days=300),
            "v2": TODAY - timedelta(days=200),
            "v3": TODAY - timedelta(days=4),
        }
        # Engaged views in the later and the earlier half of 56 days, and in total.
        self.views = {"v1": (1000, 4000, 90000), "v2": (3000, 1500, 60000)}
        self.types = {"v1": "videoOnDemand", "v2": "shorts"}

    def answer(self, name: str, request: httpx2.Request) -> httpx2.Response:
        if name in ("token", "revoke"):
            return getattr(self, name)(parse_qs(request.content.decode()))
        if request.headers["Authorization"] != f"Bearer {self.access_token}":
            return google_error(401, "authError")
        return httpx2.Response(200, json=getattr(self, name)(dict(request.url.params)))

    def token(self, form: dict[str, list[str]]) -> httpx2.Response:
        assert form["client_secret"] == [CLIENT_SECRET]
        accepted = {
            "authorization_code": ("code", CODE),
            "refresh_token": ("refresh_token", "REFRESH-TOKEN"),
        }
        field, value = accepted[form["grant_type"][0]]
        if self.is_revoked or form[field] != [value]:
            return httpx2.Response(400, json={"error": "invalid_grant"})
        self.generation += 1
        answer = {
            "access_token": self.access_token,
            "expires_in": 3599,
            "token_type": "Bearer",
            "scope": self.scopes,
        }
        if field == "code" and self.gives_refresh_token:
            answer["refresh_token"] = "REFRESH-TOKEN"
        return httpx2.Response(200, json=answer)

    def revoke(self, form: dict[str, list[str]]) -> httpx2.Response:
        self.is_revoked = form["token"] == ["REFRESH-TOKEN"]
        return httpx2.Response(200 if self.is_revoked else 400, json={})

    def channels(self, _: dict[str, str]) -> dict[str, Any]:
        if self.channel is None:
            return {"kind": "youtube#channelListResponse"}
        return {
            "items": [
                {
                    "id": self.channel,
                    "snippet": {"title": "NIA CHANNEL", "customUrl": "@nia"},
                    "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}},
                }
            ]
        }

    def playlistItems(self, parameters: dict[str, str]) -> dict[str, Any]:
        assert parameters["playlistId"] == "UU1"
        return {"items": [{"contentDetails": {"videoId": id}} for id in ("v3", "v2")]}

    def videos(self, parameters: dict[str, str]) -> dict[str, Any]:
        items = [
            {
                "id": id,
                "snippet": {
                    "title": f"MY LONG TITLE OF {id}",
                    "publishedAt": f"{self.published[id]}T10:00:00Z",
                    "liveBroadcastContent": "none",
                },
                "status": {"privacyStatus": "public"},
            }
            for id in parameters["id"].split(",")
            if id in self.published
        ]
        return {"items": items}

    def reports(self, parameters: dict[str, str]) -> dict[str, Any]:
        assert parameters["ids"] == "channel==MINE"
        start = date.fromisoformat(parameters["startDate"])
        end = min(date.fromisoformat(parameters["endDate"]), LAST_DAY)
        metrics = parameters["metrics"].split(",")
        dimensions = [i for i in parameters.get("dimensions", "").split(",") if i]
        rows: list[list[Any]] = []
        if dimensions == ["day"]:
            first = max(start, LAST_DAY - timedelta(days=59))
            days = [first + timedelta(days=n) for n in range((end - first).days + 1)]
            rows = [[str(day), *self.row(metrics, 100)] for day in days]
        elif not dimensions:
            views = 2800 if end == LAST_DAY else 5600
            rows = [self.row(metrics, views)]
        else:
            assert parameters["sort"] == "-views" and int(parameters["maxResults"]) <= 200
            asked = parameters.get("filters", "video==v1,v2").removeprefix("video==")
            part = 2 if (end - start).days > 60 else 0 if end == LAST_DAY else 1
            for id in asked.split(","):
                if id in self.views and id in self.published:
                    kind = [self.types[id]] if len(dimensions) == 2 else []
                    rows.append([id, *kind, *self.row(metrics, self.views[id][part])])
        names = [*dimensions, *metrics]
        answer = {"columnHeaders": [{"name": name} for name in names]}
        return answer | ({"rows": rows} if rows else {})

    def row(self, metrics: list[str], views: int) -> list[Any]:
        """All videos get 1 % likes, half of that comments, and a tenth shares."""
        values = {
            "views": views * 2,
            "engagedViews": views,
            "estimatedMinutesWatched": views * 3,
            "likes": views // 100,
            "comments": views // 200,
            "shares": views // 1000,
            "subscribersGained": 5,
            "subscribersLost": 1,
            "averageViewDuration": 95,
            "averageViewPercentage": 41.234,
        }
        return [values[name] for name in metrics]


class FakeInstagram(FakePlatform):
    """One account with a reel, a carousel, and an image."""

    def __init__(self) -> None:
        super().__init__()
        self.permissions: Any = "instagram_business_basic,instagram_business_manage_insights"
        self.account_type = "Media_Creator"
        self.knows_all_fields = True
        now = datetime.now(UTC)
        self.media = {
            "101": ("VIDEO", "REELS", now - timedelta(days=10)),
            "102": ("CAROUSEL_ALBUM", "FEED", now - timedelta(days=20)),
            "103": ("IMAGE", "FEED", now - timedelta(days=40)),
        }
        self.reach = {"101": 5000, "102": 800, "103": 1200}
        # Metrics that a media type does not have, by its product type.
        self.unknown: dict[str, set[str]] = {}
        # Posts without any insights.
        self.ineligible: set[str] = set()

    def answer(self, name: str, request: httpx2.Request) -> httpx2.Response:
        parameters = dict(request.url.params)
        if name == "access_token" and request.method == "POST":
            return self.exchange(parse_qs(request.content.decode()))
        if parameters["access_token"] != self.access_token:
            return meta_error(190)
        if name == "access_token":
            assert parameters["client_secret"] == CLIENT_SECRET
        if name in ("access_token", "refresh_access_token"):
            if self.is_revoked:
                return meta_error(190)
            self.generation += 1
            answer = {"access_token": self.access_token, "token_type": "bearer"}
            return httpx2.Response(200, json=answer | {"expires_in": 5183944})
        assert request.url.path.startswith("/v27.0/")
        if name == "me":
            user = {"user_id": "17841", "username": "nia", "account_type": self.account_type}
            return httpx2.Response(200, json=user)
        if name == "media":
            return self.list_media(parameters["fields"].split(","))
        return self.insights(request.url.path.split("/")[2], parameters["metric"].split(","))

    def exchange(self, form: dict[str, list[str]]) -> httpx2.Response:
        assert form["client_secret"] == [CLIENT_SECRET]
        if form["code"] != [CODE]:
            body = {"error_type": "OAuthException", "code": 400, "error_message": "DETAIL"}
            return httpx2.Response(400, json=body)
        first = {"access_token": self.access_token, "user_id": "17841"}
        answer = {"data": [first | {"permissions": self.permissions}]}
        return httpx2.Response(200, json=answer)

    def list_media(self, fields: list[str]) -> httpx2.Response:
        if "caption" in fields and not self.knows_all_fields:
            return meta_error(100)
        items = [
            {
                "id": id,
                "media_type": kind,
                "media_product_type": product,
                "permalink": f"https://www.instagram.com/p/{id}/",
                "timestamp": published.strftime("%Y-%m-%dT%H:%M:%S+0000"),
                "caption": f"MY LONG CAPTION OF {id}",
            }
            for id, (kind, product, published) in self.media.items()
        ]
        data = [{k: v for k, v in item.items() if k in fields} for item in items]
        return httpx2.Response(200, json={"data": data, "paging": {"cursors": {}}})

    def insights(self, id: str, metrics: list[str]) -> httpx2.Response:
        product = self.media[id][1]
        if id in self.ineligible or self.unknown.get(product, set()) & set(metrics):
            return meta_error(100)
        reach = self.reach[id]
        values = {
            "reach": reach,
            "views": reach * 2,
            "likes": reach // 10,
            "comments": reach // 100,
            "shares": reach // 200,
            "saved": reach // 50,
            "total_interactions": reach // 5,
        }
        data = [
            {"name": name, "period": "lifetime", "values": [{"value": values[name]}]}
            for name in metrics
        ]
        return httpx2.Response(200, json={"data": data})


def analytics_client(
    google: FakeGoogle | None, instagram: FakeInstagram | None
) -> httpx2.AsyncClient:
    async def answer(request: httpx2.Request) -> httpx2.Response:
        host = request.url.host
        fake = instagram if "instagram" in host else google
        assert request.url.scheme == "https"
        return await fake(request)

    return httpx2.AsyncClient(transport=httpx2.MockTransport(answer))


def analytics_settings(
    google: bool = True, instagram: bool = True, **values: Any
) -> Settings:
    defaults: dict[str, Any] = {
        "jwt_secret_key": SecretStr("k" * 32),
        "token_encryption_key": SecretStr(Fernet.generate_key().decode()),
        "api_public_url": "https://api.example.com",
    }
    if google:
        defaults["google_client_id"] = "google-client"
        defaults["google_client_secret"] = SecretStr(CLIENT_SECRET)
    if instagram:
        defaults["instagram_client_id"] = "instagram-client"
        defaults["instagram_client_secret"] = SecretStr(CLIENT_SECRET)
    return Settings(_env_file=None, **defaults | values)


def analytics_service(
    google: FakeGoogle | None = None,
    instagram: FakeInstagram | None = None,
    **settings: Any,
) -> Callable[[Any], AnalyticsService]:
    """Takes the infrastructure, like the application does. Only the given platforms
    are configured."""

    def create(infrastructure: Any) -> AnalyticsService:
        return AnalyticsService(
            analytics_settings(google is not None, instagram is not None, **settings),
            infrastructure,
            analytics_client(google, instagram),
        )

    return create


def without_secrets(text: str) -> bool:
    return not any(secret in text for secret in SECRETS)


