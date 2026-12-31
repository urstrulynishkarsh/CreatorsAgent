"""Connected accounts and the analytics agent, with real workflows and PostgreSQL.

The platforms and the model are imitated. Skipped unless RUN_POSTGRES_TESTS=1.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, update

from app import main
from app.agents.analytics import AnalyticsAgent, AnalyticsWithoutMemoryAgent
from app.analytics import base
from app.analytics.exceptions import AccountDisconnectedError
from app.analytics.maintenance import maintain_accounts
from app.analytics.schemas import PlatformAccount, Tokens
from app.analytics.service import AnalyticsService, RUNS_PER_DAY
from app.api.accounts import COOKIE
from app.config import Settings
from app.models import (
    ContentItem,
    ContentMetric,
    CreatorMemory,
    CreatorProfile,
    ResearchReport,
    SocialAccount,
    User,
)
from app.models.enums import (
    AccountStatus,
    MemoryKind,
    MemorySource,
    Platform,
    ReportType,
    RunStatus,
)
from app.schemas.analytics import AnalyticsResult
from app.schemas.workflows import WorkflowRequest
from app.services import content_metrics, social_accounts
from tests.conftest import FakeRedis
from tests.llm import llm_service
from tests.platforms import (
    CODE,
    GOOGLE_SCOPES,
    LAST_DAY,
    FakeGoogle,
    FakeInstagram,
    analytics_service,
    google_error,
    meta_error,
    without_secrets,
)
from tests.postgres import needs_postgres
from tests.test_trend_research import Model
from tests.test_workflows_api import log_in_for_real
from tests.workflow_app import App, running_app

pytestmark = needs_postgres

REQUEST = WorkflowRequest(user_request="How are my videos doing?", task_type="analytics")
MEMORY = "MEMORY TEXT about hating listicles"
START = LAST_DAY - timedelta(days=27)

PERIOD = {"start": str(START), "end": str(LAST_DAY)}
# Content comes after the totals, the comparison, and nothing else: see `labels`.
TOPICS = {"topics": [{"name": "Cooking", "content": ["d4", "d5", "d6"]}]}
ANALYSIS: dict[str, Any] = {
    "summary": [
        {"text": "Your Short did best.", "evidence": ["d5", "d99"]},
        {"text": "You had 123456 views.", "evidence": ["d5"]},
    ],
    "patterns": [{"text": "Shorts keep their viewers.", "evidence": ["d5"]}],
    "recommendations": [
        {
            "action": "Post 2 Shorts a week.",
            "reason": "They keep their viewers.",
            "evidence": ["d5"],
            "memories": ["m1", "m8"],
        },
        {"action": "Invent.", "reason": "Nothing.", "evidence": [], "memories": []},
    ],
    "open_questions": ["Why did the older video lose viewers?"],
}
# Everything that must be deletable.
PLATFORM_DATA = ("MY LONG TITLE", "MY LONG CAPTION", "90000", "60000", "NIA CHANNEL", "@nia")


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "RETRY_SECONDS", 0)


@asynccontextmanager
async def analytics_app(
    database: Settings,
    model: Model,
    google: FakeGoogle | None = None,
    instagram: FakeInstagram | None = None,
    **settings: Any,
) -> AsyncIterator[App]:
    def create(infrastructure: Any) -> AnalyticsService:
        infrastructure.redis = FakeRedis()
        return analytics_service(google, instagram, **settings)(infrastructure)

    async with running_app(
        database,
        AnalyticsAgent(),
        AnalyticsWithoutMemoryAgent(),
        llm=llm_service("openai", model),
        analytics=create,
    ) as app:
        yield app


async def connect(
    app: App, user_id: UUID, fake: FakeGoogle | FakeInstagram, **values: Any
) -> UUID:
    """Store a connected account, as the callback does. Returns its id."""
    is_google = isinstance(fake, FakeGoogle)
    async with app.infrastructure.session_factory() as session:
        profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == user_id)
        )
        account = await social_accounts.save_connection(
            session,
            profile.id,
            Platform.YOUTUBE if is_google else Platform.INSTAGRAM,
            PlatformAccount("UC1" if is_google else "17841", "nia"),
            Tokens(
                SecretStr(fake.access_token),
                SecretStr("REFRESH-TOKEN") if is_google else None,
                values.get("expires_at", datetime.now(UTC) + timedelta(days=50)),
                GOOGLE_SCOPES.split(),
            ),
            datetime.now(UTC),
        )
        return account.id


async def create_creator(app: App) -> tuple[UUID, UUID]:
    user_id = await app.create_creator()
    async with app.infrastructure.session_factory() as session:
        profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == user_id)
        )
        profile.niche = "Home cooking"
        memory = CreatorMemory(
            creator_profile_id=profile.id,
            kind=MemoryKind.PREFERENCE,
            source=MemorySource.CREATOR,
            content=MEMORY,
        )
        session.add(memory)
        await session.commit()
        return user_id, memory.id


async def rows(app: App, model: Any, **filters: Any) -> list[Any]:
    async with app.infrastructure.session_factory() as session:
        return list(await session.scalars(select(model).filter_by(**filters)))


async def account_of(app: App, id: UUID) -> SocialAccount | None:
    async with app.infrastructure.session_factory() as session:
        return await session.get(SocialAccount, id)


def full_model(times: int = 1) -> Model:
    return Model(*[PERIOD, TOPICS, ANALYSIS] * times)


# The agent


def test_an_analysis_explains_real_numbers_with_evidence(database: Settings) -> None:
    model, google = full_model(), FakeGoogle()

    async def main() -> None:
        async with analytics_app(database, model, google) as app:
            user_id, memory_id = await create_creator(app)
            account_id = await connect(app, user_id, google)
            result = await app.executor.start(user_id, REQUEST)
            assert result.status == RunStatus.SUCCEEDED, result.errors
            output = result.final_result
            assert AnalyticsResult.model_validate(output)

            [report] = await rows(app, ResearchReport, id=UUID(output["report_id"]))
            assert report.report_type == ReportType.ANALYTICS
            data = {item["label"]: item for item in report.sources}
            videos = {i["url"][-2:]: i for i in data.values() if i["kind"] == "content"}
            assert videos["v1"]["raw"]["engaged_views"] == 1000
            assert videos["v1"]["raw_before"]["engaged_views"] == 4000
            assert videos["v1"]["calculated"]["engaged_views_change_percent"] == -75.0
            # 10 likes, 5 comments, and 1 share.
            assert videos["v1"]["calculated"]["engagement_rate"] == 1.6
            assert videos["v3"]["raw"] == videos["v3"]["calculated"] == {}
            assert {i["account_id"] for i in data.values()} == {str(account_id)}
            [comparison] = [i for i in data.values() if i["kind"] == "comparison"]
            assert comparison["calculated"]["engaged_views_change"] == -2800
            assert comparison["based_on"] == ["d1", "d2"]
            [topic] = output["topics"]
            assert data[topic["data"]]["calculated"]["average_engaged_views"] == 2000
            rankings = {item["name"]: item["content"] for item in output["rankings"]}
            assert rankings["highest engaged_views"] == [videos["v2"]["label"]]
            assert rankings["declining engaged_views"] == [videos["v1"]["label"]]

            assert output["summary"] == [{"text": "Your Short did best.", "evidence": ["d5"]}]
            [advice] = output["recommendations"]
            assert advice["memory_ids"] == [str(memory_id)]
            assert output["memory_count"] == 1 and output["content_count"] == 3
            assert output["limitations"][-2:] == [
                "Statements left out because no data supports them: 1.",
                "Statements left out because the model wrote numbers, titles, or links"
                " itself: 1.",
            ]
            assert "**Post 2 Shorts a week.** They keep their viewers. [d5]" in report.content

            # The model gets the numbers and what they mean, and calculates nothing.
            prompt = model.prompts[2]
            for part in ("Home cooking", MEMORY, "MY LONG TITLE OF v1", '"engagement_rate": 1.6', "engaged views."):
                assert part in prompt
            assert MEMORY not in model.prompts[0] + model.prompts[1]

    asyncio.run(main())


def test_nothing_that_must_be_deletable_is_copied_elsewhere(database: Settings) -> None:
    google, instagram = FakeGoogle(), FakeInstagram()

    async def main() -> None:
        async with analytics_app(database, full_model(), google, instagram) as app:
            user_id, _ = await create_creator(app)
            await connect(app, user_id, google)
            await connect(app, user_id, instagram)
            result = await app.executor.start(user_id, REQUEST)
            assert result.status == RunStatus.SUCCEEDED, result.errors
            [attempt] = await app.attempts(result.workflow_id)
            [report] = await rows(app, ResearchReport, id=UUID(result.final_result["report_id"]))
            states = await app.execute(
                "SELECT encode(blob, 'escape') FROM langgraph.checkpoint_blobs"
                " WHERE thread_id = :id AND blob IS NOT NULL",
                id=str(result.workflow_id),
            )
            kept = " ".join(
                [
                    json.dumps(result.final_result),
                    json.dumps(attempt.output),
                    str(attempt.prompt),
                    report.content,
                    report.title,
                    *states.scalars(),
                ]
            )
            assert "Cooking" in kept
            for secret in (*PLATFORM_DATA, MEMORY):
                assert secret not in kept
            assert without_secrets(kept + str(report.sources))

    asyncio.run(main())


def test_metrics_are_stored_once(database: Settings) -> None:
    google, instagram = FakeGoogle(), FakeInstagram()

    async def main() -> None:
        async with analytics_app(database, full_model(3), google, instagram) as app:
            user_id, _ = await create_creator(app)
            youtube_id = await connect(app, user_id, google)
            instagram_id = await connect(app, user_id, instagram)
            for _ in range(2):
                result = await app.executor.start(user_id, REQUEST)
                assert result.status == RunStatus.SUCCEEDED, result.errors

            items = {i.platform_content_id: i for i in await rows(app, ContentItem, social_account_id=youtube_id)}
            assert set(items) == {"v1", "v2", "v3"}
            assert items["v2"].content_type == "short" and items["v2"].status == "published"
            assert items["v2"].published_at.hour == 10
            [metric] = await rows(app, ContentMetric, content_item_id=items["v1"].id)
            assert (metric.views, metric.likes, metric.saves) == (180000, 900, None)
            assert metric.watch_time_seconds == 90000 * 3 * 60
            assert metric.captured_at.date() == LAST_DAY + timedelta(days=1)
            # YouTube reported nothing about it.
            assert await rows(app, ContentMetric, content_item_id=items["v3"].id) == []

            reel = next(i for i in await rows(app, ContentItem, social_account_id=instagram_id) if i.content_type == "reel")
            [metric] = await rows(app, ContentMetric, content_item_id=reel.id)
            assert (metric.views, metric.saves) == (10000, 100)

            # A week later, the older measurement shows what was gained.
            await app.execute("UPDATE content_metrics SET captured_at = captured_at - interval '7 days', views = 4000 WHERE content_item_id = :id", id=reel.id)
            result = await app.executor.start(user_id, REQUEST)
            [report] = await rows(app, ResearchReport, id=UUID(result.final_result["report_id"]))
            [point] = [i for i in report.sources if i.get("url", "").endswith("/101/")]
            assert point["calculated"]["views_gained"] == 6000
            assert point["calculated"]["days_since_measurement"] == 7.0
            assert len(await rows(app, ContentMetric, content_item_id=reel.id)) == 2

    asyncio.run(main())


@pytest.mark.parametrize("by_name", [True, False])
def test_without_memory_only_the_last_prompt_differs(database: Settings, by_name: bool) -> None:
    name = "analytics_without_memory"
    other = (
        REQUEST.model_copy(update={"agent_name": name})
        if by_name
        else REQUEST.model_copy(update={"task_type": name})
    )
    model, google = full_model(2), FakeGoogle()

    async def main() -> None:
        async with analytics_app(database, model, google) as app:
            user_id, _ = await create_creator(app)
            await connect(app, user_id, google)
            first = await app.executor.start(user_id, REQUEST)
            second = await app.executor.start(user_id, other)
            assert first.status == second.status == RunStatus.SUCCEEDED
            [attempt] = await app.attempts(second.workflow_id)
            assert attempt.agent_name == name
            assert (first.final_result["memory_count"], second.final_result["memory_count"]) == (1, 0)
            assert second.final_result["recommendations"][0]["memory_ids"] == []
            assert model.prompts[:2] == model.prompts[3:5]
            with_memory, without = model.prompts[2], model.prompts[5]
            memory = f'# Memories\nm1 "preference: {MEMORY}"\n\n'
            assert memory in with_memory
            assert with_memory.replace(memory, "") == without

    asyncio.run(main())


@pytest.mark.parametrize(
    "answer", [{"start": "last month", "end": ""}, {"start": "2030-01-01", "end": "2031-01-01"}, {"start": "2001-01-01", "end": "2026-01-01"}]
)
def test_an_unusable_period_is_replaced_and_reported(database: Settings, answer: Any) -> None:
    google = FakeGoogle()

    async def main() -> None:
        async with analytics_app(database, Model(answer, TOPICS, ANALYSIS), google) as app:
            user_id, _ = await create_creator(app)
            await connect(app, user_id, google)
            result = await app.executor.start(user_id, REQUEST)
            output = result.final_result
            assert (datetime.fromisoformat(output["end"]) - datetime.fromisoformat(output["start"])).days == 27
            assert "could not be used" in output["limitations"][0]

    asyncio.run(main())


def test_production_calculates_nothing_from_youtube_without_approval(database: Settings) -> None:
    model, google = Model(PERIOD, ANALYSIS), FakeGoogle()

    async def main() -> None:
        async with analytics_app(database, model, google, app_env="production") as app:
            user_id, _ = await create_creator(app)
            await connect(app, user_id, google)
            result = await app.executor.start(user_id, REQUEST)
            assert result.status == RunStatus.SUCCEEDED, result.errors
            [report] = await rows(app, ResearchReport, id=UUID(result.final_result["report_id"]))
            assert not any(item["calculated"] for item in report.sources)
            assert any(item["raw"] for item in report.sources)
            assert any("YOUTUBE_DERIVED_METRICS_APPROVED" in i for i in result.final_result["limitations"])

    asyncio.run(main())


# What can go wrong


def test_nothing_is_read_without_an_account_or_consent(database: Settings) -> None:
    model, google = full_model(), FakeGoogle()

    async def main() -> None:
        async with analytics_app(database, model, google) as app:
            user_id, _ = await create_creator(app)
            result = await app.executor.start(user_id, REQUEST)
            assert result.error == "Connect a YouTube or Instagram account first."
            account_id = await connect(app, user_id, google)
            await app.execute("UPDATE social_accounts SET data_consent_at = NULL WHERE id = :id", id=account_id)
            result = await app.executor.start(user_id, REQUEST)
            assert result.status == RunStatus.FAILED
            assert google.requests == [] and model.requests == []

    asyncio.run(main())


def test_an_expired_token_is_renewed_and_stored_encrypted(database: Settings) -> None:
    google = FakeGoogle()

    async def main() -> None:
        async with analytics_app(database, full_model(2), google) as app:
            user_id, _ = await create_creator(app)
            account_id = await connect(app, user_id, google, expires_at=datetime.now(UTC) - timedelta(hours=3))
            await connect_other_token(app, account_id)
            result = await app.executor.start(user_id, REQUEST)
            assert result.status == RunStatus.SUCCEEDED, result.errors
            account = await account_of(app, account_id)
            assert account.access_token.get_secret_value() == google.access_token == "ACCESS-TOKEN-2"
            assert account.refresh_token.get_secret_value() == "REFRESH-TOKEN"
            assert account.token_expires_at > datetime.now(UTC)
            stored = await app.execute("SELECT access_token || refresh_token FROM social_accounts WHERE id = :id", id=account_id)
            assert without_secrets(stored.scalar_one())

            # Also when the platform refuses a token earlier than announced.
            google.generation = 7
            result = await app.executor.start(user_id, REQUEST)
            assert result.status == RunStatus.SUCCEEDED, result.errors
            assert google.generation == 8

    asyncio.run(main())


async def connect_other_token(app: App, account_id: UUID) -> None:
    async with app.infrastructure.session_factory() as session:
        await session.execute(
            update(SocialAccount).where(SocialAccount.id == account_id).values(access_token=SecretStr("OLD"))
        )
        await session.commit()


def test_a_removed_permission_ends_the_connection(database: Settings) -> None:
    google = FakeGoogle()
    google.is_revoked = True
    google.generation = 5

    async def main() -> None:
        async with analytics_app(database, Model(PERIOD, PERIOD), google) as app:
            user_id, _ = await create_creator(app)
            google.generation = 4
            account_id = await connect(app, user_id, google)
            google.generation = 5
            result = await app.executor.start(user_id, REQUEST)
            assert result.status == RunStatus.FAILED
            assert result.error == "The access to this account has ended. Connect it again."
            account = await account_of(app, account_id)
            assert account.status == AccountStatus.EXPIRED
            assert account.access_token is None and account.refresh_token is None
            requests = len(google.requests)
            await app.executor.start(user_id, REQUEST)
            assert len(google.requests) == requests

    asyncio.run(main())


def test_instagram_tokens_are_renewed_early_or_not_at_all(database: Settings) -> None:
    instagram = FakeInstagram()

    async def main() -> None:
        now = datetime.now(UTC)
        async with analytics_app(database, Model(PERIOD, TOPICS, ANALYSIS, PERIOD, TOPICS, ANALYSIS, PERIOD), None, instagram) as app:
            user_id, _ = await create_creator(app)
            account_id = await connect(app, user_id, instagram, expires_at=now + timedelta(days=20))
            assert (await app.executor.start(user_id, REQUEST)).status == RunStatus.SUCCEEDED
            assert (await account_of(app, account_id)).token_expires_at > now + timedelta(days=50)

            # The old one still works if it cannot be renewed at the moment.
            await connect(app, user_id, instagram, expires_at=now + timedelta(days=20))
            instagram.failures["refresh_access_token"] = [meta_error(2, 500)] * 3
            assert (await app.executor.start(user_id, REQUEST)).status == RunStatus.SUCCEEDED

            await connect(app, user_id, instagram, expires_at=now - timedelta(seconds=1))
            requests = len(instagram.requests)
            result = await app.executor.start(user_id, REQUEST)
            assert "Connect it again" in result.error
            assert len(instagram.requests) == requests
            assert (await account_of(app, account_id)).status == AccountStatus.EXPIRED

    asyncio.run(main())


def test_one_failing_platform_does_not_spoil_the_other(database: Settings) -> None:
    google, instagram = FakeGoogle(), FakeInstagram()
    google.failures["channels"] = [google_error(403, "quotaExceeded")]

    async def main() -> None:
        async with analytics_app(database, full_model(), google, instagram) as app:
            user_id, _ = await create_creator(app)
            await connect(app, user_id, google)
            await connect(app, user_id, instagram)
            result = await app.executor.start(user_id, REQUEST)
            assert result.status == RunStatus.SUCCEEDED, result.errors
            assert result.final_result["platforms"] == ["instagram"]
            assert "YouTube is not included: The limit for analytics is reached. Try again tomorrow." in result.final_result["limitations"]

    asyncio.run(main())


def test_only_temporary_failures_are_repeated(database: Settings) -> None:
    google = FakeGoogle()
    google.failures["channels"] = [google_error(503, "x")] * 3

    async def main() -> None:
        async with analytics_app(database, Model(PERIOD, PERIOD, TOPICS, ANALYSIS, PERIOD), google) as app:
            user_id, _ = await create_creator(app)
            await connect(app, user_id, google)
            result = await app.executor.start(user_id, REQUEST)
            assert result.status == RunStatus.SUCCEEDED, result.errors
            assert len(await app.attempts(result.workflow_id)) == 2
            assert len(await rows(app, ResearchReport, id=UUID(result.final_result["report_id"]))) == 1

            google.failures["channels"] = [google_error(403, "forbidden")]
            result = await app.executor.start(user_id, REQUEST)
            assert result.status == RunStatus.FAILED
            assert len(await app.attempts(result.workflow_id)) == 1

    asyncio.run(main())


def test_the_daily_limit_is_checked_before_anything_is_paid(database: Settings) -> None:
    model, google = Model(), FakeGoogle()

    async def main() -> None:
        async with analytics_app(database, model, google) as app:
            user_id, _ = await create_creator(app)
            await connect(app, user_id, google)
            for _ in range(RUNS_PER_DAY.attempts):
                await app.services.analytics.reserve(user_id)
            result = await app.executor.start(user_id, REQUEST)
            assert result.error == "The limit for analytics is reached. Try again tomorrow."
            assert model.requests == google.requests == []

    asyncio.run(main())


def test_an_account_disconnected_meanwhile_leaves_nothing(database: Settings) -> None:
    google = FakeGoogle()

    async def main() -> None:
        model = full_model()
        async with analytics_app(database, model, google) as app:
            user_id, _ = await create_creator(app)
            account_id = await connect(app, user_id, google)
            [profile] = await rows(app, CreatorProfile, user_id=user_id)
            answer = Model.__call__

            async def disconnect_first(request: Any) -> Any:
                if len(model.answers) == 1:  # During the last call.
                    assert await app.services.analytics.disconnect(profile.id, account_id)
                return await answer(model, request)

            object.__setattr__(app.services, "llm", llm_service("openai", disconnect_first))
            result = await app.executor.start(user_id, REQUEST)
            assert result.error == "An account was disconnected while it was analyzed."
            assert await rows(app, ResearchReport, creator_profile_id=profile.id) == []
            assert await rows(app, ContentItem, creator_profile_id=profile.id) == []

    asyncio.run(main())


def test_an_early_refusal_by_instagram_ends_the_connection(database: Settings) -> None:
    instagram = FakeInstagram()

    async def main() -> None:
        async with analytics_app(database, Model(PERIOD), None, instagram) as app:
            user_id, _ = await create_creator(app)
            account_id = await connect(app, user_id, instagram)
            instagram.generation = 9  # The token is refused, long before its end.
            result = await app.executor.start(user_id, REQUEST)
            assert "Connect it again" in result.error
            assert (await account_of(app, account_id)).status == AccountStatus.EXPIRED

    asyncio.run(main())


def test_late_writes_do_not_overwrite_a_new_connection(database: Settings) -> None:
    google = FakeGoogle()

    async def main() -> None:
        async with analytics_app(database, Model(), google) as app:
            user_id, _ = await create_creator(app)
            account_id = await connect(app, user_id, google)
            sessions = app.infrastructure.session_factory
            async with sessions() as session:
                old = await social_accounts.read_credentials(session, account_id)
            google.generation = 2
            assert await connect(app, user_id, google) == account_id
            async with sessions() as session:
                await social_accounts.mark_expired(session, account_id, old.version)
                await social_accounts.save_tokens(
                    session, account_id, old.version, old.tokens
                )
            account = await account_of(app, account_id)
            assert account.status == AccountStatus.CONNECTED
            assert account.access_token.get_secret_value() == "ACCESS-TOKEN-2"

    asyncio.run(main())


def test_the_database_functions_check_owner_and_consent_themselves(
    database: Settings,
) -> None:
    google = FakeGoogle()

    async def main() -> None:
        async with analytics_app(database, Model(), google) as app:
            user_id, _ = await create_creator(app)
            account_id = await connect(app, user_id, google)
            sessions = app.infrastructure.session_factory
            async with sessions() as session:
                assert not await social_accounts.disconnect(
                    session, uuid.uuid4(), account_id
                )
            await app.execute(
                "UPDATE social_accounts SET data_consent_at = NULL WHERE id = :id",
                id=account_id,
            )
            async with sessions() as session:
                with pytest.raises(AccountDisconnectedError):
                    await content_metrics.save_analytics_report(
                        session, uuid.uuid4(), {account_id}, ResearchReport()
                    )

    asyncio.run(main())


# Disconnecting and retention


async def analyzed_creator(app: App, *fakes: Any) -> tuple[UUID, list[UUID], UUID]:
    user_id, _ = await create_creator(app)
    accounts = [await connect(app, user_id, fake) for fake in fakes]
    result = await app.executor.start(user_id, REQUEST)
    assert result.status == RunStatus.SUCCEEDED, result.errors
    return user_id, accounts, UUID(result.final_result["report_id"])


def test_disconnecting_deletes_the_data_of_this_account_only(database: Settings) -> None:
    google, instagram = FakeGoogle(), FakeInstagram()

    async def main() -> None:
        async with analytics_app(database, full_model(), google, instagram) as app:
            user_id, [youtube_id, instagram_id], report_id = await analyzed_creator(app, google, instagram)
            [profile] = await rows(app, CreatorProfile, user_id=user_id)
            [own] = [i for i in await rows(app, ContentItem, social_account_id=youtube_id) if i.platform_content_id == "v1"]
            await app.execute("UPDATE content_items SET body = 'MY SCRIPT' WHERE id = :id", id=own.id)

            assert await app.services.analytics.disconnect(uuid.uuid4(), youtube_id) is None
            assert await account_of(app, youtube_id)
            assert await app.services.analytics.disconnect(profile.id, youtube_id) is True
            assert google.is_revoked
            assert await account_of(app, youtube_id) is None

            # What the creator wrote here is not the platform's.
            items = await rows(app, ContentItem, creator_profile_id=profile.id)
            assert {i.platform for i in items if i.id != own.id} == {"instagram"}
            [kept] = [i for i in items if i.id == own.id]
            assert (kept.body, kept.platform_content_id) == ("MY SCRIPT", None)
            assert await rows(app, ContentMetric, content_item_id=own.id) == []

            [report] = await rows(app, ResearchReport, id=report_id)
            for item in report.sources:
                if item["provider"] == "youtube":
                    assert set(item) == {"label", "provider", "kind", "retrieved_at", "expired"}
                else:
                    assert item["account_id"] == str(instagram_id) and "expired" not in item

            # Instagram has no request for it, so the creator has to do it.
            assert await app.services.analytics.disconnect(profile.id, instagram_id) is False
            assert await account_of(app, instagram_id) is None

    asyncio.run(main())


async def age(app: App, account_id: UUID, days: int) -> None:
    values = {"id": account_id, "days": days}
    await app.execute("UPDATE social_accounts SET token_expires_at = now() - make_interval(days => :days) WHERE id = :id", **values)
    await app.execute("UPDATE content_items SET updated_at = now() - make_interval(days => :days) WHERE social_account_id = :id", **values)


def test_youtube_data_is_confirmed_or_deleted_in_time(database: Settings) -> None:
    google = FakeGoogle()

    async def main() -> None:
        async with analytics_app(database, full_model(), google) as app:
            _, [account_id], report_id = await analyzed_creator(app, google)

            async def maintain() -> set[str]:
                await maintain_accounts(app.services.analytics, app.infrastructure.session_factory)
                items = await rows(app, ContentItem, social_account_id=account_id)
                return {item.platform_content_id for item in items}

            requests = len(google.requests)
            assert await maintain() == {"v1", "v2", "v3"}
            assert len(google.requests) == requests

            # The access is still valid, but one video is gone.
            await age(app, account_id, 25)
            del google.published["v1"]
            assert await maintain() == {"v2", "v3"}
            account = await account_of(app, account_id)
            assert account.token_expires_at > datetime.now(UTC)
            [item, *_] = await rows(app, ContentItem, social_account_id=account_id)
            assert item.updated_at > datetime.now(UTC) - timedelta(minutes=1)

            # The creator removed the access on YouTube.
            google.is_revoked = True
            await age(app, account_id, 25)
            assert await maintain() == {"v2", "v3"}
            assert (await account_of(app, account_id)).status == AccountStatus.EXPIRED
            await age(app, account_id, 29)
            assert await maintain() == set()
            account = await account_of(app, account_id)
            assert account.username is None and account.token_expires_at is None
            [report] = await rows(app, ResearchReport, id=report_id)
            assert all(item["expired"] for item in report.sources)

    asyncio.run(main())


# The API


@pytest.fixture
def platforms(api: TestClient) -> Iterator[tuple[FakeGoogle, FakeInstagram]]:
    google, instagram = FakeGoogle(), FakeInstagram()
    original = main.app.state.analytics
    main.app.state.analytics = analytics_service(google, instagram)(main.app.state.infrastructure)
    yield google, instagram
    main.app.state.analytics = original


URL = "/api/v1/accounts"
AGREED = {"agree_to_analysis": True}


def start(api: TestClient, creator: Any, platform: str = "youtube") -> str:
    answer = api.post(f"{URL}/{platform}/connect", json=AGREED, **creator)
    assert answer.status_code == 200, answer.text
    cookie = answer.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    query = parse_qs(urlsplit(answer.json()["authorization_url"]).query)
    assert query["redirect_uri"] == [f"https://api.example.com{URL}/{platform}/callback"]
    return query["state"][0]


def test_connecting_and_disconnecting(api: TestClient, platforms: Any, capsys: Any) -> None:
    creator = log_in_for_real(api)
    for platform, name in (("youtube", "@nia"), ("instagram", "nia")):
        state = start(api, creator, platform)
        path = f"{URL}/{platform}/callback"
        answer = api.get(path, params={"state": state, "code": CODE})
        assert answer.status_code == 200, answer.text
        assert answer.headers["Referrer-Policy"] == "no-referrer"
        account = answer.json()
        assert (account["username"], account["status"]) == (name, "connected")
        assert account["data_consent_at"]
        assert "token" not in str(set(account) - {"token_expires_at"})
        assert without_secrets(answer.text)
        assert COOKIE not in api.cookies
        # The address of the callback cannot be used again.
        assert api.get(path, params={"state": state, "code": CODE}).status_code == 400

    # Connecting again renews the same account.
    api.get(f"{URL}/youtube/callback", params={"state": start(api, creator), "code": CODE})
    accounts = api.get(URL, **creator).json()
    assert [item["platform"] for item in accounts] == ["youtube", "instagram"]

    other = log_in_for_real(api)
    assert api.get(URL, **other).json() == []
    path = f"{URL}/{accounts[0]['id']}"
    assert api.delete(path, **other).status_code == 404
    assert api.delete(path).status_code == 401
    assert api.delete(path, **creator).json() == {"access_revoked": True}
    assert api.delete(path, **creator).status_code == 404
    assert len(api.get(URL, **creator).json()) == 1
    assert without_secrets(capsys.readouterr().err)


def test_connecting_needs_consent_and_the_same_browser(api: TestClient, platforms: Any) -> None:
    google, _ = platforms
    creator = log_in_for_real(api)
    for body in ({}, {"agree_to_analysis": False}):
        assert api.post(f"{URL}/youtube/connect", json=body, **creator).status_code == 422
    assert api.post(f"{URL}/youtube/connect", json=AGREED).status_code == 401
    assert api.post(f"{URL}/tiktok/connect", json=AGREED, **creator).status_code == 422

    state = start(api, creator)
    api.cookies.clear()
    callback = f"{URL}/youtube/callback"
    assert api.get(callback, params={"state": state, "code": CODE}).status_code == 400
    assert api.get(callback, params={"state": "invented", "code": CODE}).status_code == 400
    denied = api.get(callback, params={"state": start(api, creator), "error": "access_denied"})
    assert denied.status_code == 400
    assert denied.json()["error"]["message"] == "You did not give access to the account."
    google.scopes = "https://www.googleapis.com/auth/youtube.readonly"
    partly = api.get(callback, params={"state": start(api, creator), "code": CODE})
    assert "allow all of them" in partly.json()["error"]["message"]
    assert api.get(URL, **creator).json() == []


def test_a_disabled_user_cannot_finish_connecting(api: TestClient, platforms: Any) -> None:
    creator = log_in_for_real(api)
    state = start(api, creator)
    user_id = UUID(api.get("/api/v1/auth/me", **creator).json()["id"])

    async def disable() -> None:
        async with main.app.state.infrastructure.session_factory() as session:
            await session.execute(
                update(User).where(User.id == user_id).values(is_active=False)
            )
            await session.commit()

    api.portal.call(disable)
    parameters = {"state": state, "code": CODE}
    assert api.get(f"{URL}/youtube/callback", params=parameters).status_code == 400


def test_without_setup_connecting_is_unavailable(api: TestClient) -> None:
    creator = log_in_for_real(api)
    main_service = main.app.state.analytics
    main.app.state.analytics = analytics_service()(main.app.state.infrastructure)
    try:
        answer = api.post(f"{URL}/youtube/connect", json=AGREED, **creator)
    finally:
        main.app.state.analytics = main_service
    assert answer.status_code == 503
    assert answer.json()["error"]["message"] == "YouTube is not set up."


def test_reports_belong_to_their_creator(api: TestClient) -> None:
    creator, other = log_in_for_real(api), log_in_for_real(api)
    profile_id = UUID(api.get("/api/v1/creator/profile", **creator).json()["id"])
    ids = {kind: uuid.uuid4() for kind in ("new", "old", "trend")}
    source = {
        "label": "d1", "provider": "youtube", "kind": "account", "account_id": str(uuid.uuid4()),
        "raw": {"views": 5}, "calculated": {}, "retrieved_at": "2026-12-01T00:00:00Z",
    }

    async def insert() -> None:
        async with main.app.state.infrastructure.session_factory() as session:
            for kind, id in ids.items():
                session.add(
                    ResearchReport(
                        id=id, creator_profile_id=profile_id, title=kind, content="x", sources=[source],
                        report_type="trend" if kind == "trend" else "analytics",
                        created_at=datetime.now(UTC) - timedelta(days=40 if kind == "old" else 0),
                    )
                )
            await session.commit()

    api.portal.call(insert)
    path = "/api/v1/analytics/reports/"
    report = api.get(f"{path}{ids['new']}", **creator).json()
    assert report["data"][0]["raw"] == {"views": 5}
    assert "engaged views" in report["calculations"]["youtube"]["engagement_rate"]
    assert list(report["metrics"]) == ["youtube"]
    assert api.get(f"{path}{ids['old']}", **creator).json()["data"][0] == {
        "label": "d1", "provider": "youtube", "kind": "account",
        "retrieved_at": "2026-12-01T00:00:00Z", "expired": True,
    }
    assert api.get(f"{path}{ids['new']}", **other).status_code == 404
    assert api.get(f"{path}{ids['trend']}", **creator).status_code == 404
    assert api.get(f"{path}{ids['new']}").status_code == 401
    assert api.get(f"{path}x", **creator).status_code == 422

