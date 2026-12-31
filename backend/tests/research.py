"""Imitates the APIs that research uses: YouTube's, and Tavily's for the web."""

from types import SimpleNamespace
from typing import Any

import httpx2
from pydantic import SecretStr

from app.config import Settings
from app.research.service import ResearchService
from tests.conftest import FakeRedis

KEY = "youtube-key-that-must-stay-secret"
WEB_KEY = "tavily-key-that-must-stay-secret"


class FakeYouTube:
    """Has one channel, @rival, and finds the same videos for every search."""

    def __init__(self) -> None:
        self.found = ["v1", "v2"]
        self.uploads = ["v2", "v3"]
        self.gone: set[str] = set()
        self.requests: list[httpx2.Request] = []
        # By method: an exception or a response to use instead.
        self.failures: dict[str, Any] = {}

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        method = request.url.path.rsplit("/", 1)[1]
        failure = self.failures.get(method)
        if isinstance(failure, Exception):
            raise failure
        if failure is not None:
            return failure
        body = getattr(self, method)(request.url.params)
        return httpx2.Response(200, json=body)

    def calls(self, method: str) -> list[dict[str, str]]:
        return [
            dict(request.url.params)
            for request in self.requests
            if request.url.path.endswith(f"/{method}")
        ]

    def search(self, _: Any) -> dict[str, Any]:
        return {"items": [{"id": {"videoId": id}} for id in self.found]}

    def channels(self, parameters: Any) -> dict[str, Any]:
        if parameters.get("forHandle") != "@rival":
            return {"kind": "youtube#channelListResponse"}  # Without items.
        return {
            "items": [
                {
                    "id": "UC1",
                    "snippet": {"title": "RIVAL CHANNEL"},
                    "statistics": {"viewCount": "900", "videoCount": "3"},
                    "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}},
                }
            ]
        }

    def playlistItems(self, parameters: Any) -> dict[str, Any]:
        assert parameters["playlistId"] == "UU1"
        return {"items": [{"contentDetails": {"videoId": id}} for id in self.uploads]}

    def videos(self, parameters: Any) -> dict[str, Any]:
        ids = parameters["id"].split(",")
        assert len(ids) <= 50
        return {"items": [self.video(id) for id in ids if id not in self.gone]}

    def video(self, id: str) -> dict[str, Any]:
        return {
            "id": id,
            "snippet": {
                "title": f"TITLE OF {id}",
                "channelTitle": f"CHANNEL OF {id}",
                "publishedAt": "2026-12-20T10:00:00Z",
                "tags": ["ai", "tools"],
            },
            "statistics": {"viewCount": "123456", "likeCount": "0"},
            "contentDetails": {"duration": "PT4M13S"},
        }


def refusal(status: int, reason: str) -> httpx2.Response:
    """The short form. See test_research.py for whole answers."""
    error = {"code": status, "message": "YOUTUBE DETAIL", "errors": [{"reason": reason}]}
    return httpx2.Response(status, json={"error": error})


class FakeWeb:
    """Imitates Tavily. Finds the same pages for every search."""

    def __init__(self) -> None:
        self.results: list[dict[str, Any]] = [
            {
                "title": "PAGE TITLE",
                "url": "https://www.news.example/ai",
                "content": "PAGE SNIPPET",
                "score": 0.9,
                "published_date": "Fri, 11 Dec 2026 17:00:00 GMT",
            }
        ]
        self.failure: Any = None
        self.requests: list[httpx2.Request] = []

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if isinstance(self.failure, Exception):
            raise self.failure
        body = {"query": "x", "answer": None, "images": [], "results": self.results}
        return self.failure or httpx2.Response(200, json=body)


def research_service(
    youtube: FakeYouTube | None = None, web: FakeWeb | None = None, **values: Any
) -> ResearchService:
    """Only the given sources are configured."""

    async def answer(request: httpx2.Request) -> httpx2.Response:
        fake = {"youtube.googleapis.com": youtube, "api.tavily.com": web}
        return await fake[request.url.host](request)

    defaults = {
        "youtube_api_key": SecretStr(KEY if youtube else ""),
        "tavily_api_key": SecretStr(WEB_KEY if web else ""),
        "jwt_secret_key": SecretStr("k" * 32),
    }
    return ResearchService(
        Settings(_env_file=None, **defaults | values),
        SimpleNamespace(redis=FakeRedis()),
        httpx2.AsyncClient(transport=httpx2.MockTransport(answer)),
    )
