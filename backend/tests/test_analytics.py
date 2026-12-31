"""Tests of calculations, checks of the model's texts, and the platforms' APIs.

None of them needs a database, and no request leaves this machine.
"""

import asyncio
import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from pydantic import SecretStr, ValidationError

from app.analytics import base, oauth
from app.analytics.analysis import RULES, Analysis, Earlier, compare, engagement_rate, split, summarize
from app.analytics.evidence import ClaimFilter
from app.analytics.exceptions import (
    AccountNotConnectedError,
    AnalyticsError,
    AnalyticsLimitError,
    AnalyticsNotConfiguredError,
    AnalyticsUnavailableError,
    AuthorizationExpiredError,
    MissingPermissionError,
    NotEligibleError,
)
from app.analytics.providers.instagram import InstagramAnalyticsProvider
from app.analytics.providers.youtube import YouTubeAnalyticsProvider
from app.analytics.schemas import ContentPerformance, Performance, Period, read_number
from app.logging_config import HideCallbackSecrets
from app.models.enums import ContentType, Platform
from app.schemas.analytics import (
    PerformanceAnalysis,
    RecommendationDraft,
    Statement,
    TopicDraft,
    TopicPlan,
)
from tests.conftest import FakeRedis
from tests.platforms import (
    CLIENT_SECRET,
    CODE,
    LAST_DAY,
    TODAY,
    FakeGoogle,
    FakeInstagram,
    analytics_client,
    analytics_service,
    analytics_settings,
    google_error,
    meta_error,
    without_secrets,
)

YOUTUBE, INSTAGRAM = RULES[Platform.YOUTUBE], RULES[Platform.INSTAGRAM]
RECENT = Period(start=LAST_DAY - timedelta(days=27), end=LAST_DAY)
REDIRECT = "https://api.example.com/callback"
ACCOUNT = uuid.uuid4()


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "RETRY_SECONDS", 0)


# Calculations


def test_engagement_rate_has_the_documented_denominator() -> None:
    values = {"engaged_views": 200, "views": 1000, "likes": 6, "comments": 3, "shares": 1}
    assert engagement_rate(values, YOUTUBE) == 5.0
    values = {"reach": 400, "views": 1, "likes": 10, "comments": 5, "shares": 3, "saves": 2}
    assert engagement_rate(values, INSTAGRAM) == 5.0


@pytest.mark.parametrize("change", [{"engaged_views": 0}, {"engaged_views": None}, {"likes": None}])
def test_there_is_no_rate_without_a_denominator_or_with_a_missing_part(change: Any) -> None:
    values = {"engaged_views": 200, "likes": 6, "comments": 3, "shares": 1} | change
    values = {name: value for name, value in values.items() if value is not None}
    assert engagement_rate(values, YOUTUBE) is None


def test_comparison_handles_zero_and_missing_values() -> None:
    now = {"views": 150, "likes": 5, "comments": 2, "minutes_watched": 9}
    before = {"views": 200, "likes": 0, "shares": 4, "minutes_watched": 3}
    assert compare(now, before, {"minutes_watched"}) == {
        "views_change": -50,
        "views_change_percent": -25.0,
        "likes_change": 5,  # From zero, there is no percentage.
    }


def test_groups_count_only_content_that_has_the_value() -> None:
    group = summarize(
        [
            {"reach": 100, "likes": 10, "comments": 0, "shares": 0, "saves": 0},
            {"reach": 900, "likes": 10, "comments": 0, "shares": 0, "saves": 0},
            {"likes": 4, "average_view_seconds": 3},
            {},
        ],
        INSTAGRAM,
    )
    assert group["content_count"] == 4
    assert (group["total_reach"], group["average_reach"]) == (1000, 500.0)
    assert (group["total_likes"], group["average_likes"]) == (24, 8.0)
    # Of the whole group, and not the average of 10 % and 1.1 %.
    assert group["engagement_rate"] == 2.0
    assert not any("average_view_seconds" in name for name in group)
    assert summarize([{}], INSTAGRAM) == {"content_count": 1}


def test_periods_before_are_equally_long_and_weeks_are_whole() -> None:
    period = Period(start=date(2026, 3, 1), end=date(2026, 3, 31))
    before = period.before()
    assert (before.start, before.end) == (date(2026, 1, 29), date(2026, 2, 28))
    assert before.days == period.days == 31
    weeks = split(period, 7)
    assert [week.days for week in weeks] == [7, 7, 7, 7]
    assert weeks[-1].end == period.end


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), "12", None, True, 2**63])
def test_what_is_no_count_is_missing(value: Any) -> None:
    assert read_number(value) is None


def performance(platform: Platform = Platform.YOUTUBE, **values: Any) -> Performance:
    end = values.pop("end", date(2026, 7, 31))
    period = Period(start=end - timedelta(days=27), end=end)
    now = datetime(2026, 8, 3, tzinfo=UTC)
    defaults = {"measured_at": now, "retrieved_at": now, "previous_period": period.before()}
    return Performance(platform=platform, period=period, **defaults | values)


def content(id: str, age: int, now: Any = None, before: Any = None, **values: Any) -> Any:
    day = datetime(2026, 7, 31, tzinfo=UTC) - timedelta(days=age)
    metric = {"engaged_views": now} if now is not None else {}
    earlier = {"engaged_views": before} if before is not None else {}
    defaults: dict[str, Any] = {"content_type": ContentType.VIDEO, "title": id, "url": None}
    return ContentPerformance(
        platform_content_id=id, published_at=day, current=metric, previous=earlier,
        **defaults | values,
    )


def analyze(data: Performance, earlier: Any = None, calculate: bool = True) -> Analysis:
    analysis = Analysis()
    analysis.add_account(ACCOUNT, data, earlier or {}, calculate=calculate)
    return analysis


def named(analysis: Analysis, name: str) -> list[str | None]:
    """The names of what a ranking or a group contains."""
    [point] = [i for i in analysis.points.values() if i.name == name]
    return [analysis.points[label].name for label in point.based_on]


def test_rankings_leave_out_new_content_and_content_without_values() -> None:
    items = [
        content("best", 200, 900, 1000),
        content("good", 200, 500, 100),
        content("weak", 200, 100, 700),
        content("new", 3, 1, None),
        content("younger", 40, 300, 800),  # Not public during the whole time before.
        content("unknown", 200, None, 50),
    ]
    analysis = analyze(performance(content=items))
    assert named(analysis, "highest engaged_views") == ["best", "good"]
    assert named(analysis, "lowest engaged_views") == ["weak", "younger"]
    assert named(analysis, "declining engaged_views") == ["weak", "best"]
    points = {i.name: i for i in analysis.points.values() if i.kind == "content"}
    assert points["weak"].raw == {"engaged_views": 100}
    assert points["weak"].raw_before == {"engaged_views": 700}
    assert points["weak"].calculated["engaged_views_change"] == -600
    assert points["younger"].calculated == {}
    assert points["unknown"].raw == {}


@pytest.mark.parametrize(("end", "is_compared"), [(date(2026, 7, 31), True), (date(2026, 12, 1), False)])
def test_views_are_not_compared_across_a_new_definition(end: date, is_compared: bool) -> None:
    values = {"views": 10, "minutes_watched": 5, "engaged_views": 4}
    analysis = analyze(performance(end=end, current=values, previous=values))
    [comparison] = [i for i in analysis.points.values() if i.kind == "comparison"]
    assert "engaged_views_change" in comparison.calculated
    assert ("views_change" in comparison.calculated) == is_compared
    assert ("minutes_watched_change" in comparison.calculated) == is_compared
    assert any("changed what it counts" in i for i in analysis.limitations) != is_compared


def test_periods_with_unequal_data_are_reported() -> None:
    days = {date(2026, 7, 31) - timedelta(days=n): {"engaged_views": 1} for n in range(40)}
    data = performance(by_day=days, current={"likes": 1}, previous={"likes": 1})
    analysis = analyze(data)
    assert "YouTube: There is data for 28 days of the period, and for 12 days of the one before, so they are not fully comparable." in analysis.limitations
    [weeks] = [i for i in analysis.points.values() if i.kind == "weeks"]
    # Weeks without any data are missing, not zero.
    assert weeks.calculated == {"part_3": 5, "part_4": 7, "part_5": 7, "part_6": 7, "part_7": 7, "part_8": 7}


def test_totals_are_compared_with_the_stored_measurement() -> None:
    item = content("reel", 20, total={"reach": 500, "likes": 9})
    earlier = {"reel": Earlier({"likes": 4, "views": 3}, days_ago=7.0)}
    analysis = analyze(performance(Platform.INSTAGRAM, content=[item]), earlier)
    [point] = [i for i in analysis.points.values() if i.kind == "content"]
    assert point.raw == {"reach": 500, "likes": 9} and point.raw_is_total
    assert point.calculated == {"likes_gained": 5, "days_since_measurement": 7.0}


def test_without_approval_nothing_is_calculated() -> None:
    items = [content(name, 200, n, 5) for n, name in enumerate("abcdef")]
    values = {"engaged_views": 4}
    days = {date(2026, 7, 31) - timedelta(days=n): values for n in range(40)}
    data = performance(content=items, current=values, previous=values, by_day=days)
    analysis = analyze(data, calculate=False)
    assert {point.kind for point in analysis.points.values()} == {"account", "content", "ranking"}
    assert not any(point.calculated for point in analysis.points.values())


def test_topics_never_mix_accounts() -> None:
    analysis = analyze(performance(content=[content("a", 90, 10), content("b", 90, 30)]))
    items = [content("c", 9, total={"reach": 5}), content("d", 9, total={"reach": 7})]
    other = performance(Platform.INSTAGRAM, content=items)
    analysis.add_account(uuid.uuid4(), other, {}, calculate=True)
    labels = {i.name: label for label, i in analysis.points.items() if i.kind == "content"}
    analysis.add_topics({"Cooking": [*labels.values(), "d99", labels["a"]]})
    topics = [i for i in analysis.points.values() if i.kind == "topic"]
    assert [topic.platform for topic in topics] == ["youtube", "instagram"]
    assert topics[0].calculated["average_engaged_views"] == 20
    assert topics[1].calculated["average_reach"] == 6


# Texts of the model


@pytest.fixture
def claims() -> ClaimFilter:
    titles = ["What I think of GPT-5 today", "Short"]
    analysis = analyze(performance(content=[content(t[:5].strip(), 90, 5, title=t) for t in titles]))
    analysis.add_account(uuid.uuid4(), performance(Platform.INSTAGRAM, content=[content("c", 9, total={"reach": 5})]), {}, calculate=True)
    return ClaimFilter(analysis.points, "How were the last 90 days?")


@pytest.mark.parametrize(
    "text",
    [
        "Views rose to 4,000.",
        "It grew by 12%.",
        "It got 3x more views.",
        "Engagement went up 90 percent.",  # Though 90 is in the request.
        "Your video what I think of  GPT-5 today did well.",
        "See https://example.com",
        " ",
    ],
)
def test_numbers_titles_and_links_of_the_model_are_dropped(text: str, claims: ClaimFilter) -> None:
    assert claims.statements([Statement(text=text, evidence=["d1"])]) == []
    assert "wrote numbers, titles, or links itself: 1" in claims.limitations[0]


def test_statements_need_evidence_about_one_account(claims: ClaimFilter) -> None:
    kept = claims.statements(
        [
            Statement(text="Videos about GPT-5 did well in 90 days.", evidence=["d1", "d1", "d77"]),
            Statement(text="Invented.", evidence=["d77"]),
            Statement(text="Unfounded.", evidence=[]),
            Statement(text="YouTube beats Instagram.", evidence=["d1", "d5"]),
        ]
    )
    assert [(i.text, i.evidence) for i in kept] == [("Videos about GPT-5 did well in 90 days.", ["d1"])]
    assert "no data supports them: 2." in claims.limitations[0]
    assert "different accounts" in claims.limitations[1]


def test_advice_may_have_small_numbers_but_no_promises(claims: ClaimFilter) -> None:
    def advise(action: str, reason: str = "They did well.") -> list[Any]:
        draft = RecommendationDraft(action=action, reason=reason, evidence=["d1"], memories=["m1", "m9"])
        analysis = PerformanceAnalysis(summary=[], patterns=[], recommendations=[draft], open_questions=[])
        return claims.recommendations(analysis, {"m1": ACCOUNT})

    [kept] = advise("Post 2 Shorts a week, with a hook in the first 5 seconds.")
    assert kept.memory_ids == [ACCOUNT]
    assert advise("Do this to get 5000 views.") == []
    assert advise("Do this to grow 40%.") == []
    assert advise("Post more.", reason="They had 12 likes.") == []


def test_topics_must_group_real_content(claims: ClaimFilter) -> None:
    drafts = [
        ("GPT-5", ["d1", "d2", "d77"]),
        ("Single", ["d1", "d1"]),
        ("The 900 best", ["d1", "d2"]),
        ("Ranking", ["d3", "d99"]),
    ]
    plan = TopicPlan(topics=[TopicDraft(name=n, content=c) for n, c in drafts])
    assert claims.topics(plan) == {"GPT-5": ["d1", "d2"]}


# YouTube


def youtube(fake: FakeGoogle) -> YouTubeAnalyticsProvider:
    return YouTubeAnalyticsProvider("google-client", SecretStr(CLIENT_SECRET), analytics_client(fake, None))


def instagram(fake: FakeInstagram) -> InstagramAnalyticsProvider:
    return InstagramAnalyticsProvider("ig-client", SecretStr(CLIENT_SECRET), analytics_client(None, fake))


def read(fake: FakeGoogle | FakeInstagram, period: Period = RECENT) -> Performance:
    if isinstance(fake, FakeGoogle):
        work = youtube(fake).get_performance(SecretStr(fake.access_token), "UC1", period)
    else:
        work = instagram(fake).get_performance(SecretStr(fake.access_token), "17841", period)
    return asyncio.run(work)


def test_youtube_numbers_come_only_from_the_analytics_api() -> None:
    fake = FakeGoogle()
    data = read(fake)
    assert data.current["engaged_views"] == 2800 and data.current["views"] == 5600
    assert data.previous["engaged_views"] == 5600
    assert data.current["average_view_percentage"] == 41.234
    items = {item.platform_content_id: item for item in data.content}
    assert items["v1"].current["engaged_views"] == 1000
    assert items["v1"].previous["engaged_views"] == 4000
    assert items["v1"].total["engaged_views"] == 90000
    assert items["v2"].content_type == ContentType.SHORT
    # No row means that YouTube reported nothing, which is not zero.
    assert items["v3"].current == items["v3"].total == {}
    assert "YouTube reported nothing about 1 videos." in data.limitations[-1]
    assert all("statistics" not in call["part"] for call in fake.calls("videos") + fake.calls("channels"))
    # Until the end of the last day in Pacific Time.
    assert data.measured_at.date() == LAST_DAY + timedelta(days=1)
    assert data.measured_at.utcoffset() in (timedelta(hours=-8), timedelta(hours=-7))


def test_youtube_period_ends_where_the_data_ends() -> None:
    data = read(FakeGoogle(), Period(start=TODAY - timedelta(days=9), end=TODAY))
    assert data.period.end == LAST_DAY
    assert data.previous_period.days == data.period.days == 7
    assert any(f"ends on {LAST_DAY}" in text for text in data.limitations)
    with pytest.raises(NotEligibleError, match="no data for this period yet"):
        read(FakeGoogle(), Period(start=TODAY, end=TODAY))


def test_youtube_columns_are_read_by_their_headers() -> None:
    fake = FakeGoogle()
    answer = fake.reports

    def shuffled(parameters: dict[str, str]) -> dict[str, Any]:
        table = answer(parameters)
        table["columnHeaders"].reverse()
        return table | {"rows": [row[::-1] for row in table.get("rows", [])]}

    fake.reports = shuffled
    assert read(fake).current == read(FakeGoogle()).current


def test_youtube_works_without_content_types_and_deleted_videos() -> None:
    fake = FakeGoogle()
    del fake.published["v1"]
    original = fake.answer

    def answer(name: str, request: httpx2.Request) -> httpx2.Response:
        if "creatorContentType" in request.url.params.get("dimensions", ""):
            return google_error(400, "badRequest")
        return original(name, request)

    fake.answer = answer
    data = read(fake)
    assert {item.platform_content_id for item in data.content} == {"v2", "v3"}
    assert all(item.content_type is None for item in data.content)
    assert "YouTube did not say which videos are Shorts." in data.limitations


@pytest.mark.parametrize(
    ("failure", "expected", "requests"),
    [
        (google_error(403, "quotaExceeded"), AnalyticsLimitError, 1),
        (google_error(403, "rateLimitExceeded"), AnalyticsUnavailableError, 3),
        (google_error(429, "x"), AnalyticsUnavailableError, 3),
        (google_error(503, "backendError"), AnalyticsUnavailableError, 3),
        (google_error(403, "insufficientPermissions"), MissingPermissionError, 1),
        (google_error(403, "forbidden"), MissingPermissionError, 1),
        (google_error(403, "accessNotConfigured"), AnalyticsNotConfiguredError, 1),
        (google_error(401, "authError"), AuthorizationExpiredError, 1),
        (google_error(401, "youtubeSignupRequired"), NotEligibleError, 1),
        (httpx2.ConnectTimeout("DETAIL"), AnalyticsUnavailableError, 3),
        (httpx2.Response(200, text="<html>"), AnalyticsUnavailableError, 3),
    ],
)
def test_youtube_errors(failure: Any, expected: type[AnalyticsError], requests: int) -> None:
    fake = FakeGoogle()
    fake.failures["channels"] = [failure] * 3
    with pytest.raises(AnalyticsError) as error:
        read(fake)
    assert type(error.value) is expected
    assert len(fake.requests) == requests
    assert "DETAIL" not in error.value.message


def test_short_failures_are_repeated() -> None:
    fake = FakeGoogle()
    fake.failures["reports"] = [google_error(503, "x"), httpx2.ReadError("x")]
    assert read(fake).current


def test_a_long_waiting_time_is_not_waited_for() -> None:
    fake = FakeGoogle()
    fake.failures["channels"] = [httpx2.Response(429, headers={"Retry-After": "3600"})]
    with pytest.raises(AnalyticsUnavailableError):
        read(fake)
    assert len(fake.requests) == 1


def test_another_channel_is_never_read() -> None:
    fake = FakeGoogle()
    fake.channel = "UC2"
    with pytest.raises(AuthorizationExpiredError):
        read(fake)
    assert not fake.calls("reports")


# Instagram


def test_instagram_totals() -> None:
    data = read(FakeInstagram())
    items = {item.platform_content_id: item for item in data.content}
    assert items["101"].total == {
        "reach": 5000, "views": 10000, "likes": 500, "comments": 50,
        "shares": 25, "saves": 100, "interactions": 1000,
    }
    assert [item.content_type for item in data.content] == ["reel", "carousel", "post"]
    assert data.current == {} and data.by_day == {}
    assert any("totals since each post was published" in text for text in data.limitations)


def test_instagram_metrics_that_a_media_type_does_not_have_are_left_out() -> None:
    fake = FakeInstagram()
    fake.unknown = {"FEED": {"views", "shares"}}
    now = datetime.now(UTC)
    fake.media["104"], fake.reach["104"] = ("IMAGE", "FEED", now - timedelta(days=5)), 50
    fake.media["105"], fake.reach["105"] = ("IMAGE", "FEED", now - timedelta(days=5)), 60
    data = read(fake)
    items = {item.platform_content_id: item for item in data.content}
    assert "views" in items["101"].total
    for id in ("102", "103", "104", "105"):
        assert set(items[id].total) == {"reach", "likes", "comments", "saves", "interactions"}
    assert "Instagram gave no views, shares for posts." in data.limitations
    # What the first post taught is used for the others.
    assert len([r for r in fake.requests if r.url.path.endswith("/105/insights")]) == 1


def test_instagram_posts_without_insights_do_not_spoil_the_rest() -> None:
    fake = FakeInstagram()
    fake.ineligible = {"101", "103"}
    data = read(fake)
    assert [bool(item.total) for item in data.content] == [False, True, False]
    assert "Instagram posts without insights: 2." in data.limitations


def test_instagram_without_captions() -> None:
    fake = FakeInstagram()
    fake.knows_all_fields = False
    data = read(fake)
    assert all(item.title is None for item in data.content)
    assert "Instagram did not give the captions of posts." in data.limitations
    assert data.content[0].content_type == ContentType.VIDEO


@pytest.mark.parametrize(
    ("failure", "expected", "requests"),
    [
        (meta_error(190, 401), AuthorizationExpiredError, 1),
        (meta_error(10, 403), MissingPermissionError, 1),
        (meta_error(200, 403), MissingPermissionError, 1),
        (meta_error(4, 403), AnalyticsLimitError, 1),
        (meta_error(80002), AnalyticsLimitError, 1),
        (meta_error(2, 500), AnalyticsUnavailableError, 3),
        (httpx2.ReadTimeout("DETAIL"), AnalyticsUnavailableError, 3),
    ],
)
def test_instagram_errors(failure: Any, expected: type[AnalyticsError], requests: int) -> None:
    fake = FakeInstagram()
    fake.failures["media"] = [failure] * 3
    with pytest.raises(AnalyticsError) as error:
        read(fake)
    assert type(error.value) is expected
    assert len(fake.requests) == requests
    assert "DETAIL" not in error.value.message


def test_instagram_without_the_insights_permission() -> None:
    fake = FakeInstagram()
    fake.failures["insights"] = [meta_error(10, 403)] * 3
    with pytest.raises(MissingPermissionError):
        read(fake)


# OAuth


@pytest.mark.parametrize("name", ["youtube", "instagram"])
def test_the_authorization_asks_for_nothing_unnecessary(name: str) -> None:
    provider = youtube(FakeGoogle()) if name == "youtube" else instagram(FakeInstagram())
    url = provider.authorization_url("STATE", REDIRECT)
    query = parse_qs(urlsplit(url).query)
    assert query["state"] == ["STATE"] and query["redirect_uri"] == [REDIRECT]
    assert CLIENT_SECRET not in url
    [scope] = query["scope"]
    if name == "youtube":
        assert scope.split() == [
            "https://www.googleapis.com/auth/yt-analytics.readonly",
            "https://www.googleapis.com/auth/youtube.readonly",
        ]
        assert query["access_type"] == ["offline"]
    else:
        assert scope == "instagram_business_basic,instagram_business_manage_insights"


def test_google_tokens() -> None:
    fake = FakeGoogle()

    async def main() -> None:
        provider = youtube(fake)
        tokens = await provider.exchange_code(CODE, REDIRECT)
        assert "TOKEN" not in repr(tokens)
        assert tokens.refresh_token.get_secret_value() == "REFRESH-TOKEN"
        renewed = await provider.refresh(tokens)
        assert renewed.access_token != tokens.access_token
        # Google does not send it again.
        assert renewed.refresh_token == tokens.refresh_token
        assert await provider.revoke(renewed)
        with pytest.raises(AuthorizationExpiredError):
            await provider.refresh(renewed)
        assert not await provider.revoke(tokens.__class__(SecretStr("x"), None, tokens.expires_at, []))

    asyncio.run(main())


@pytest.mark.parametrize("permissions", ["string", "list"])
def test_instagram_tokens_last_long(permissions: str) -> None:
    fake = FakeInstagram()
    if permissions == "list":
        fake.permissions = fake.permissions.split(",")

    async def main() -> None:
        tokens = await instagram(fake).exchange_code(CODE, REDIRECT)
        assert tokens.expires_at > datetime.now(UTC) + timedelta(days=59)
        renewed = await instagram(fake).refresh(tokens)
        assert renewed.access_token.get_secret_value() == "ACCESS-TOKEN-3"

    asyncio.run(main())


@pytest.mark.parametrize("case", ["google", "instagram", "no refresh token"])
def test_all_permissions_are_needed(case: str) -> None:
    google, meta = FakeGoogle(), FakeInstagram()
    google.scopes = "https://www.googleapis.com/auth/youtube.readonly"
    meta.permissions = "instagram_business_basic"
    provider: Any = instagram(meta) if case == "instagram" else youtube(google)
    expected: type[AnalyticsError] = MissingPermissionError
    if case == "no refresh token":
        google.scopes = FakeGoogle().scopes
        google.gives_refresh_token = False
        expected = AccountNotConnectedError
    with pytest.raises(expected):
        asyncio.run(provider.exchange_code(CODE, REDIRECT))


@pytest.mark.parametrize("name", ["youtube", "instagram"])
def test_a_wrong_code_is_tried_only_once(name: str) -> None:
    fake: Any = FakeGoogle() if name == "youtube" else FakeInstagram()
    provider = youtube(fake) if name == "youtube" else instagram(fake)
    with pytest.raises(AccountNotConnectedError):
        asyncio.run(provider.exchange_code("wrong", REDIRECT))
    assert len(fake.requests) == 1


def test_ineligible_accounts() -> None:
    google, meta = FakeGoogle(), FakeInstagram()
    google.channel, meta.account_type = None, "PERSONAL"
    with pytest.raises(NotEligibleError, match="no YouTube channel"):
        asyncio.run(youtube(google).get_account(SecretStr("ACCESS-TOKEN-1")))
    with pytest.raises(NotEligibleError, match="professional"):
        asyncio.run(instagram(meta).get_account(SecretStr("ACCESS-TOKEN-1")))


def test_a_state_works_once_for_one_browser_and_platform() -> None:
    redis, user_id = FakeRedis(), uuid.uuid4()

    async def main() -> None:
        async def start() -> oauth.Pending:
            return await oauth.remember(redis, user_id, Platform.YOUTUBE)

        async def refuse(*arguments: Any) -> None:
            with pytest.raises(AccountNotConnectedError):
                await oauth.recall(redis, *arguments)

        pending = await start()
        assert pending.state not in str(redis.values) and pending.browser_key not in str(redis.values)
        assert pending.state not in repr(pending)
        found = await oauth.recall(redis, Platform.YOUTUBE, pending.state, pending.browser_key)
        assert found.user_id == user_id
        await refuse(Platform.YOUTUBE, pending.state, pending.browser_key)

        # Someone else who was sent the address does not have the cookie.
        await refuse(Platform.YOUTUBE, (await start()).state, None)
        await refuse(Platform.YOUTUBE, (await start()).state, pending.browser_key)
        pending = await start()
        await refuse(Platform.INSTAGRAM, pending.state, pending.browser_key)

    asyncio.run(main())


# Settings and logs


def test_platforms_need_a_client_and_the_encryption_key() -> None:
    def configured(**values: Any) -> bool:
        create = analytics_service(FakeGoogle(), **values)
        return create(None).is_configured

    assert configured()
    assert not configured(google_client_secret=SecretStr(""))
    assert not configured(token_encryption_key=SecretStr(""))
    assert not analytics_service()(None).is_configured


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"app_env": "development"}, True),
        ({"app_env": "production"}, False),
        ({"app_env": "production", "youtube_derived_metrics_approved": True}, True),
    ],
)
def test_deployed_calculations_on_youtube_need_approval(values: Any, expected: bool) -> None:
    service = analytics_service(FakeGoogle(), **values)(None)
    assert service.may_calculate(Platform.YOUTUBE) is expected
    assert service.may_calculate(Platform.INSTAGRAM)


@pytest.mark.parametrize(
    "values",
    [
        {"token_encryption_key": SecretStr("not-a-key-but-secret")},
        {"app_env": "production", "api_public_url": "http://api.example.com"},
    ],
)
def test_unsafe_settings_are_refused_without_quoting_them(values: Any) -> None:
    with pytest.raises(ValidationError) as error:
        analytics_settings(**values)
    assert "not-a-key" not in str(error.value)


def test_the_access_log_hides_the_code() -> None:
    path = f"/api/v1/accounts/youtube/callback?state=x&code={CODE}"
    arguments = ("127.0.0.1:1", "GET", path, "1.1", 200)
    record = logging.LogRecord("uvicorn.access", 20, "", 0, '%s - "%s %s HTTP/%s" %d', arguments, None)
    assert HideCallbackSecrets().filter(record)
    assert record.getMessage() == '127.0.0.1:1 - "GET /api/v1/accounts/youtube/callback HTTP/1.1" 200'
    assert any(isinstance(i, HideCallbackSecrets) for i in logging.getLogger("uvicorn.access").filters)


def test_requests_do_not_log_secrets(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    google, meta = FakeGoogle(), FakeInstagram()
    google.failures["token"] = [google_error(503, "x")]
    meta.failures["access_token"] = [httpx2.ConnectError("x")]
    meta.failures["media"] = [meta_error(2, 500)]
    for work in (
        youtube(google).exchange_code(CODE, REDIRECT),
        instagram(meta).exchange_code(CODE, REDIRECT),
        instagram(meta).get_performance(SecretStr(meta.access_token), "17841", RECENT),
    ):
        try:
            asyncio.run(work)
        except AnalyticsError:
            pass
    logs = [str(vars(record)) for record in caplog.records if record.name.startswith("app.")]
    assert len(logs) == 3 and without_secrets("".join(logs))

