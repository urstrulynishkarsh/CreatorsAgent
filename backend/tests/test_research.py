"""Tests of the research service and its providers. Only the network is imitated."""

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from pydantic import ValidationError

from app.agents.exceptions import AgentTemporaryError
from app.config import Settings
from app.research.exceptions import (
    ResearchError,
    ResearchLimitError,
    ResearchNotConfiguredError,
    ResearchUnavailableError,
)
from app.research.providers.youtube import _channel_lookup
from app.research.schemas import ResearchFindings, ResearchQuery
from app.research.service import RUNS_PER_DAY
from tests.research import (
    KEY,
    WEB_KEY,
    FakeWeb,
    FakeYouTube,
    refusal,
    research_service,
)


QUERY = ResearchQuery(
    searches=["ai tools"], published_after=datetime(2026, 12, 1, tzinfo=UTC)
)


def ask(youtube: FakeYouTube, **values: Any) -> ResearchFindings:
    query = QUERY.model_copy(update=values)
    return asyncio.run(research_service(youtube).research(query))


def ask_web(web: FakeWeb, youtube: FakeYouTube | None = None) -> ResearchFindings:
    return asyncio.run(research_service(youtube, web).research(QUERY))


def google_error(kind: str) -> httpx2.Response:
    """Whole errors in Google's format. That of a wrong key was copied from the API.

    The others follow its documentation, because they cannot be provoked without a key.
    """
    status, name, reason, info = {
        "quotaExceeded": (403, "PERMISSION_DENIED", "quotaExceeded", None),
        "perDay": (429, "RESOURCE_EXHAUSTED", "rateLimitExceeded", "1/d/{project}"),
        "perMinute": (429, "RESOURCE_EXHAUSTED", "rateLimitExceeded", "1/min/{project}"),
        "badKey": (400, "INVALID_ARGUMENT", "badRequest", None),
    }[kind]
    message = "YOUTUBE DETAIL"
    details = []
    if kind == "badKey":
        details = [
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "API_KEY_INVALID",
                "domain": "googleapis.com",
                "metadata": {"service": "youtube.googleapis.com"},
            },
            {
                "@type": "type.googleapis.com/google.rpc.LocalizedMessage",
                "locale": "en-US",
                "message": message,
            },
        ]
    elif info:
        details = [
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "RATE_LIMIT_EXCEEDED",
                "domain": "googleapis.com",
                "metadata": {"service": "youtube.googleapis.com", "quota_unit": info},
            }
        ]
    error = {
        "code": status,
        "message": message,
        "errors": [{"message": message, "domain": "global", "reason": reason}],
        "status": name,
        "details": details,
    }
    return httpx2.Response(status, json={"error": error})


def test_videos_are_returned_with_the_values_that_youtube_gave() -> None:
    youtube = FakeYouTube()
    findings = ask(youtube, language="pt-BR")

    assert [source.title for source in findings.sources] == ["TITLE OF v1", "TITLE OF v2"]
    video = findings.sources[0]
    assert video.url == "https://www.youtube.com/watch?v=v1"
    assert video.published_at == datetime(2026, 12, 20, 10, tzinfo=UTC)
    assert video.duration == "PT4M13S"
    assert not video.is_competitor
    # Zero likes are known, but the number of comments is not.
    assert video.statistics == {"views": 123456, "likes": 0}
    [search] = youtube.calls("search")
    assert search["q"] == "ai tools"
    assert search["type"] == "video"
    assert search["publishedAfter"] == "2026-12-01T00:00:00Z"
    assert search["relevanceLanguage"] == "pt"


def test_competitors_are_found_without_using_the_search_quota() -> None:
    youtube = FakeYouTube()
    findings = ask(youtube, searches=[], competitors=["@rival", "@nobody"])

    assert youtube.calls("search") == []
    assert findings.competitors_found == ["@rival"]
    assert [source.kind for source in findings.sources] == ["channel", "video", "video"]
    assert all(source.is_competitor for source in findings.sources)
    # The number of subscribers is hidden.
    assert findings.sources[0].statistics == {"views": 900, "videos": 3}


def test_a_video_that_was_found_twice_is_returned_once_as_a_competitors() -> None:
    youtube = FakeYouTube()
    findings = ask(youtube, searches=["a", "b"], competitors=["@rival"])

    videos = {s.url[-2:]: s.is_competitor for s in findings.sources if s.kind == "video"}
    assert videos == {"v1": False, "v2": True, "v3": True}
    assert len(findings.sources) == 4


def test_one_run_uses_a_limited_part_of_the_quota() -> None:
    youtube = FakeYouTube()
    ask(youtube, searches=[str(n) for n in range(9)], competitors=["@rival"] * 9)

    assert len(youtube.calls("search")) == 3
    assert len(youtube.calls("channels")) == 5


def test_many_videos_are_asked_for_in_parts() -> None:
    youtube = FakeYouTube()
    youtube.found = [f"x{n}" for n in range(60)]

    assert len(ask(youtube).sources) == 60
    assert len(youtube.calls("videos")) == 2


def test_missing_videos_and_empty_channels_are_left_out() -> None:
    youtube = FakeYouTube()
    youtube.gone = {"v1"}
    youtube.failures["playlistItems"] = refusal(404, "playlistNotFound")
    findings = ask(youtube, competitors=["@rival"])

    assert [source.title for source in findings.sources] == ["RIVAL CHANNEL", "TITLE OF v2"]


@pytest.mark.parametrize(
    ("competitor", "platforms", "expected"),
    [
        ("rival", [], {"forHandle": "@rival"}),
        ("@rival", ["youtube", "instagram"], {"forHandle": "@rival"}),
        ("@rival", ["instagram"], None),
        ("https://www.youtube.com/@rival/videos", ["instagram"], {"forHandle": "@rival"}),
        ("https://youtube.com/channel/UC1", [], {"id": "UC1"}),
        ("https://m.youtube.com/user/old", [], {"forUsername": "old"}),
        ("https://www.youtube.com/c/custom", [], None),
        ("https://www.youtube.com/channel", [], None),
        ("https://www.instagram.com/rival", [], None),
        ("https://youtube.com.example.org/@rival", [], None),
    ],
)
def test_competitors_are_only_looked_up_where_they_can_be(
    competitor: str, platforms: list[str], expected: dict[str, str] | None
) -> None:
    assert _channel_lookup(competitor, platforms) == expected


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (refusal(403, "quotaExceeded"), ResearchLimitError),
        (refusal(403, "rateLimitExceeded"), ResearchUnavailableError),
        (refusal(403, "accessNotConfigured"), ResearchNotConfiguredError),
        (refusal(400, "API_KEY_INVALID"), ResearchNotConfiguredError),
        (refusal(400, "invalidParameter"), ResearchError),
        (refusal(429, "x"), ResearchUnavailableError),
        (google_error("quotaExceeded"), ResearchLimitError),
        (google_error("perDay"), ResearchLimitError),
        (google_error("perMinute"), ResearchUnavailableError),
        (google_error("badKey"), ResearchNotConfiguredError),
        (httpx2.Response(200, json={"items": [{"id": {}}]}), ResearchError),
        (httpx2.Response(503, text="<html>"), ResearchUnavailableError),
        (httpx2.Response(200, text="<html>"), ResearchUnavailableError),
        (httpx2.ConnectError("x"), ResearchUnavailableError),
        (httpx2.ReadTimeout("x"), ResearchUnavailableError),
    ],
)
def test_failures_become_our_errors(
    failure: Any, expected: type[ResearchError], caplog: pytest.LogCaptureFixture
) -> None:
    youtube = FakeYouTube()
    youtube.failures["search"] = failure

    with caplog.at_level(logging.DEBUG), pytest.raises(ResearchError) as error:
        ask(youtube)

    assert type(error.value) is expected
    assert error.value.retryable is (expected is ResearchUnavailableError)
    assert isinstance(error.value, AgentTemporaryError) is error.value.retryable
    assert "YOUTUBE DETAIL" not in error.value.message + caplog.text


def test_the_key_is_sent_only_in_a_header(caplog: pytest.LogCaptureFixture) -> None:
    youtube = FakeYouTube()
    with caplog.at_level(logging.DEBUG):
        ask(youtube)

    for request in youtube.requests:
        assert request.headers["X-Goog-Api-Key"] == KEY
        assert request.url.host == "youtube.googleapis.com"
        assert KEY not in str(request.url)
    assert KEY not in caplog.text


def test_each_creator_has_a_daily_limit() -> None:
    service = research_service(FakeYouTube())

    async def main() -> None:
        creator = uuid.uuid4()
        for _ in range(RUNS_PER_DAY.attempts):
            await service.reserve(creator)
        with pytest.raises(ResearchLimitError):
            await service.reserve(creator)
        await service.reserve(uuid.uuid4())

    asyncio.run(main())


def test_without_a_key_nothing_is_requested() -> None:
    service = research_service()

    assert not service.is_configured
    with pytest.raises(ResearchNotConfiguredError):
        asyncio.run(service.reserve(uuid.uuid4()))
    with pytest.raises(ResearchNotConfiguredError, match="No research source"):
        asyncio.run(service.research(QUERY))


# The web


def test_pages_are_returned_as_they_were_found() -> None:
    web = FakeWeb()
    [page] = ask_web(web).sources

    assert page.model_dump(exclude={"retrieved_at"}, exclude_defaults=True) == {
        "provider": "tavily",
        "kind": "page",
        "url": "https://www.news.example/ai",
        "title": "PAGE TITLE",
        "domain": "news.example",
        "snippet": "PAGE SNIPPET",
        "search": "ai tools",
        "published_at": datetime(2026, 12, 11, 17, tzinfo=UTC),
    }
    [request] = web.requests
    body = json.loads(request.content)
    assert body["query"] == "ai tools"
    assert body["start_date"] == "2026-12-01"
    assert body["include_answer"] is False
    assert "youtube.com" in body["exclude_domains"]
    assert request.headers["Authorization"] == f"Bearer {WEB_KEY}"


@pytest.mark.parametrize(
    "changes",
    [
        {"url": "https://www.youtube.com/watch?v=1"},
        {"url": "https://youtu.be/1"},
        {"url": "ftp://news.example/x"},
        {"url": "javascript:alert(1)"},
        {"url": "/relative"},
        {"url": "https://[broken"},
        {"title": ""},
        {"title": None},
    ],
)
def test_pages_that_cannot_be_cited_or_are_youtubes_are_left_out(
    changes: dict[str, Any],
) -> None:
    web = FakeWeb()
    web.results.append(web.results[0] | {"url": "https://other.example/"} | changes)

    assert [page.domain for page in ask_web(web).sources] == ["news.example"]


@pytest.mark.parametrize("date", [None, "", "yesterday"])
def test_an_unknown_date_stays_unknown(date: str | None) -> None:
    web = FakeWeb()
    web.results[0] |= {"published_date": date, "content": None}
    [page] = ask_web(web).sources

    assert page.published_at is None
    assert page.snippet is None


def test_a_page_with_forbidden_characters_can_be_stored() -> None:
    web = FakeWeb()
    page = web.results[0] | {"title": "A\x00B\nC", "content": "x\ud800"}
    web.failure = httpx2.Response(200, text=json.dumps({"results": [page]}))
    [page] = ask_web(web).sources

    assert (page.title, page.snippet) == ("A B C", "x")


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (httpx2.Response(401), ResearchNotConfiguredError),
        (httpx2.Response(429, headers={"Retry-After": "60"}), ResearchUnavailableError),
        (httpx2.Response(432), ResearchLimitError),
        (httpx2.Response(433), ResearchLimitError),
        (httpx2.Response(434), ResearchUnavailableError),
        (httpx2.Response(500), ResearchUnavailableError),
        (httpx2.Response(422), ResearchError),
        (httpx2.Response(200, text="<html>"), ResearchUnavailableError),
        (httpx2.Response(200, json={"results": [{}]}), ResearchError),
        (httpx2.Response(200, json=[]), ResearchError),
        (httpx2.ReadTimeout("x"), ResearchUnavailableError),
        (httpx2.ConnectError("x"), ResearchUnavailableError),
    ],
)
def test_failures_of_the_web_search_become_our_errors(
    failure: Any, expected: type[ResearchError], caplog: pytest.LogCaptureFixture
) -> None:
    web = FakeWeb()
    web.failure = failure
    with caplog.at_level(logging.DEBUG), pytest.raises(ResearchError) as error:
        ask_web(web)

    assert type(error.value) is expected
    assert WEB_KEY not in caplog.text
    assert "ai tools" not in caplog.text


# Several sources


def test_everything_that_was_found_is_returned_together() -> None:
    findings = ask_web(FakeWeb(), FakeYouTube())

    assert [source.provider for source in findings.sources] == ["youtube"] * 2 + ["tavily"]
    assert findings.limitations == []


def test_a_source_that_is_not_set_up_is_named() -> None:
    assert ask(FakeYouTube()).limitations == [
        "Web research is unavailable: it is not set up."
    ]
    findings = ask_web(FakeWeb())
    assert findings.limitations == ["YouTube research is unavailable: it is not set up."]
    assert findings.competitors_found is None


def test_one_failing_source_does_not_spoil_the_others() -> None:
    youtube, web = FakeYouTube(), FakeWeb()
    youtube.failures["search"] = google_error("quotaExceeded")
    findings = ask_web(web, youtube)

    assert [source.provider for source in findings.sources] == ["tavily"]
    assert findings.limitations == [
        f"YouTube research failed: {ResearchLimitError.message}"
    ]


def test_if_nothing_was_found_a_failure_is_an_error() -> None:
    youtube, web = FakeYouTube(), FakeWeb()
    youtube.failures["search"] = google_error("quotaExceeded")
    web.results = []
    with pytest.raises(ResearchLimitError):
        ask_web(web, youtube)

    web.failure = httpx2.Response(500)
    with pytest.raises(ResearchUnavailableError):  # Because a retry may help.
        ask_web(web, youtube)


@pytest.mark.parametrize(
    ("app_env", "approved", "expected"),
    [
        ("development", False, True),
        ("staging", False, False),
        ("production", False, False),
        ("production", True, True),
    ],
)
def test_youtube_needs_approval_outside_development(
    app_env: str, approved: bool, expected: bool
) -> None:
    service = research_service(
        FakeYouTube(), app_env=app_env, youtube_cross_channel_approved=approved
    )
    assert service.is_configured is expected


@pytest.mark.parametrize("days", [0, 30])
def test_youtube_data_cannot_be_kept_for_30_days(days: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, youtube_retention_days=days)
