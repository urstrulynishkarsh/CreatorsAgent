"""The strategy agents in real workflows, with what the other agents really saved.

The platforms, the sources, and the model are imitated. Skipped unless
RUN_POSTGRES_TESTS=1.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from app import main
from app.agents.analytics import AnalyticsAgent
from app.agents.strategy import StrategyAgent, StrategyWithoutMemoryAgent
from app.agents.trend_research import TrendResearchAgent
from app.config import Settings
from app.models import (
    AgentRun,
    ContentItem,
    ContentMetric,
    CreatorMemory,
    CreatorProfile,
    ResearchReport,
)
from app.models.enums import (
    ContentStatus,
    ContentType,
    MemoryKind,
    MemorySource,
    MemoryStatus,
    Platform,
    ReportType,
    RunStatus,
)
from app.schemas.strategy import StrategyResult
from app.schemas.workflows import WorkflowRequest
from app.services import strategy_reports
from tests import test_analytics_flow as analytics_flow
from tests import test_trend_research as trend_flow
from tests.conftest import FakeRedis
from tests.llm import llm_service
from tests.platforms import FakeGoogle, FakeInstagram, analytics_service
from tests.postgres import needs_postgres
from tests.research import FakeWeb, FakeYouTube, research_service
from tests.strategy import CALENDAR, MEMORY, STRATEGY, entry
from tests.test_trend_research import Model
from tests.test_workflows_api import follow, log_in_for_real
from tests.workflow_app import App, running_app

pytestmark = needs_postgres

REQUEST = WorkflowRequest(user_request="Plan my week", task_type="strategy")
WITHOUT = REQUEST.model_copy(update={"agent_name": "strategy_without_memory"})
BOTH = ["youtube", "instagram"]


@asynccontextmanager
async def strategy_app(
    database: Settings,
    *answers: Any,
    google: FakeGoogle | None = None,
    instagram: FakeInstagram | None = None,
    model: Model | None = None,
    **settings: Any,
) -> AsyncIterator[App]:
    def create(infrastructure: Any) -> Any:
        infrastructure.redis = FakeRedis()
        return analytics_service(google, instagram, **settings)(infrastructure)

    async with running_app(
        database,
        TrendResearchAgent(),
        AnalyticsAgent(),
        StrategyAgent(),
        StrategyWithoutMemoryAgent(),
        llm=llm_service("openai", model or Model(*answers)),
        research=research_service(FakeYouTube(), FakeWeb()),
        analytics=create,
    ) as app:
        yield app


async def create_creator(app: App, **profile_values: Any) -> tuple[UUID, UUID]:
    """Return the ids of the user and of their profile."""
    user_id = await app.create_creator()
    values = {
        "niche": "Home cooking",
        "target_audience": "Working parents aged 25 to 40",
        "content_goals": ["Reach 50,000 subscribers"],
        "competitors": ["@rival"],
        "timezone": "Asia/Kolkata",
    }
    async with app.infrastructure.session_factory() as session:
        profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == user_id)
        )
        for name, value in (values | profile_values).items():
            setattr(profile, name, value)
        for content, status in (
            (MEMORY, MemoryStatus.ACTIVE),
            ("ARCHIVED TEXT", MemoryStatus.ARCHIVED),
        ):
            session.add(
                CreatorMemory(
                    creator_profile_id=profile.id,
                    kind=MemoryKind.PREFERENCE,
                    source=MemorySource.CREATOR,
                    status=status,
                    content=content,
                )
            )
        await session.commit()
        return user_id, profile.id


async def do(app: App, user_id: UUID, task_type: str) -> dict[str, Any]:
    request = WorkflowRequest(user_request="Go", task_type=task_type)
    result = await app.executor.start(user_id, request)
    assert result.status == RunStatus.SUCCEEDED, result.errors
    return result.final_result


async def plan(app: App, user_id: UUID, request: WorkflowRequest = REQUEST) -> Any:
    result = await app.executor.start(user_id, request)
    assert result.status == RunStatus.SUCCEEDED, result.errors
    return result


async def evidence_of(
    app: App, profile_id: UUID, report_id: str, max_age_days: int = 28
) -> dict[str, Any]:
    async with app.infrastructure.session_factory() as session:
        report, _ = await strategy_reports.get_strategy(session, profile_id, UUID(report_id))
        found = await strategy_reports.find_evidence(
            session, profile_id, report.sources, max_age_days
        )
    return {item["label"]: item for item in found}


# Labels of the data depend on how much there is, so the answers name many of them.
MANY = [f"d{n}" for n in range(1, 60)]
WITH_DATA = STRATEGY | {
    "platform_recommendations": [
        STRATEGY["platform_recommendations"][0] | {"platform": name, "evidence": MANY}
        for name in BOTH
    ]
}
SOURCES = [
    trend_flow.SEARCHES,
    trend_flow.ANALYSIS,
    analytics_flow.PERIOD,
    analytics_flow.TOPICS,
    analytics_flow.ANALYSIS,
]
TREND = STRATEGY["trending_topics"][0] | {"evidence": ["t2"]}
PATTERN = STRATEGY["competitor_patterns"][0] | {"evidence": ["t4"]}
FULL = WITH_DATA | {"trending_topics": [TREND], "competitor_patterns": [PATTERN]}


def test_a_strategy_combines_what_the_other_agents_found(database: Settings) -> None:
    google, instagram = FakeGoogle(), FakeInstagram()
    model = Model(*SOURCES, FULL, CALENDAR)

    async def main() -> None:
        async with strategy_app(database, model=model, google=google, instagram=instagram) as app:
            user_id, profile_id = await create_creator(app)
            for fake in (google, instagram):
                await analytics_flow.connect(app, user_id, fake)
            trend = await do(app, user_id, "trend_research")
            analytics = await do(app, user_id, "analytics")
            requests = len(google.requests) + len(instagram.requests)
            result = await plan(app, user_id)
            output = StrategyResult.model_validate(result.final_result)

            # Everything comes from what is stored.
            assert len(google.requests) + len(instagram.requests) == requests
            for prompt in model.prompts[-2:]:
                for part in ("Home cooking", MEMORY, "Agents: Many {demos}.", "Weekly news.",
                             "MY LONG TITLE OF v1", "MY LONG CAPTION", '"engaged_views": 1000'):
                    assert part in prompt, part
                # The sources of strangers and suggestions of other agents are left out.
                for part in ("ARCHIVED TEXT", "TITLE OF v3 ", "CHANNEL OF", "Build an agent", "Post 2 Shorts"):
                    assert part not in prompt, part

            assert [str(item.report_id) for item in output.used_reports] == [
                trend["report_id"], analytics["report_id"],
            ]
            assert output.used_reports[0].agent_name == "trend_research"
            assert output.trending_topics[0].evidence == ["t2"]
            assert len(output.calendar) == 7 and output.memory_count == 1
            assert not any("performance is unknown" in text for text in output.missing_data)
            for advice in output.platform_recommendations:
                assert advice.basis == ["own_data"]

            evidence = await evidence_of(app, profile_id, str(output.report_id))
            assert evidence["t2"]["finding"] == "Agents: Many {demos}."
            [source] = evidence["t2"]["data"]
            assert source["label"] == "s2" and source["url"].startswith("https://")
            for advice in output.platform_recommendations:
                for label in advice.evidence:
                    [data] = evidence[label]["data"]
                    assert data["provider"] == advice.platform
            assert any(i["data"] and i["data"][0].get("raw") for i in evidence.values())
            assert evidence["p1"]["kind"] == "niche" and evidence["p1"]["data"] == []

            [attempt] = await app.attempts(result.workflow_id)
            assert (attempt.agent_name, attempt.input_tokens) == ("strategy", 20)
            history = await app.executor.history(user_id, result.workflow_id)
            assert [item.event_type for item in history] == ["plan", "select_agent", "run_agent", "finish"]

    asyncio.run(main())


def test_nothing_that_must_be_deletable_is_copied(database: Settings) -> None:
    google, instagram = FakeGoogle(), FakeInstagram()

    async def main() -> None:
        async with strategy_app(database, *SOURCES, FULL, CALENDAR, google=google, instagram=instagram) as app:
            user_id, profile_id = await create_creator(app)
            youtube_id = await analytics_flow.connect(app, user_id, google)
            await analytics_flow.connect(app, user_id, instagram)
            await do(app, user_id, "trend_research")
            await do(app, user_id, "analytics")
            result = await plan(app, user_id)
            report_id = result.final_result["report_id"]

            rows = await app.execute(
                "SELECT to_jsonb(r)::text FROM agent_runs r WHERE id = :id OR parent_run_id = :id"
                " UNION ALL SELECT to_jsonb(e)::text FROM agent_events e WHERE agent_run_id = :id"
                " UNION ALL SELECT to_jsonb(p)::text FROM research_reports p WHERE id = :report"
                " UNION ALL SELECT encode(blob, 'escape') FROM langgraph.checkpoint_blobs"
                " WHERE thread_id = CAST(:id AS text) AND blob IS NOT NULL",
                id=result.workflow_id,
                report=UUID(report_id),
            )
            stored = " ".join(rows.scalars())
            assert "Quick dinners" in stored
            for secret in (*analytics_flow.PLATFORM_DATA, MEMORY, "TITLE OF", "CHANNEL OF", "123456"):
                assert secret not in stored, secret

            # So deleting the data where it is kept is enough.
            assert await app.services.analytics.disconnect(profile_id, youtube_id)
            evidence = await evidence_of(app, profile_id, report_id)
            data = {
                advice["platform"]: [evidence[label]["data"][0] for label in advice["evidence"]]
                for advice in result.final_result["platform_recommendations"]
            }
            assert all(set(i) <= {"label", "provider", "kind", "retrieved_at", "expired"} for i in data["youtube"])
            assert not any("expired" in item for item in data["instagram"])
            # The same goes for YouTube's data in research, once its time is over.
            await app.execute("UPDATE research_reports SET created_at = now() - interval '29 days' WHERE creator_profile_id = :id", id=profile_id)
            evidence = await evidence_of(app, profile_id, report_id)
            assert evidence["t2"]["data"][0]["expired"] and "title" not in evidence["t2"]["data"][0]

    asyncio.run(main())


def test_memories_are_the_only_difference(database: Settings) -> None:
    """The comparison of RQ2 needs this. It says nothing about which one is better."""
    google = FakeGoogle()
    model = Model(*SOURCES, *[FULL, CALENDAR] * 2)

    async def main() -> None:
        async with strategy_app(database, model=model, google=google) as app:
            user_id, _ = await create_creator(app)
            await analytics_flow.connect(app, user_id, google)
            await do(app, user_id, "trend_research")
            await do(app, user_id, "analytics")
            first = await plan(app, user_id)
            second = await plan(app, user_id, WITHOUT)

            bodies = [json.loads(request.content) for request in model.requests[-4:]]
            memory = f'# Memories\nm1 "preference: {MEMORY}"\n\n'
            for body in bodies[:2]:
                assert memory in body["messages"][-1]["content"]
                body["messages"][-1]["content"] = body["messages"][-1]["content"].replace(memory, "")
            assert bodies[:2] == bodies[2:]

            [attempt] = await app.attempts(second.workflow_id)
            assert attempt.agent_name == "strategy_without_memory"
            assert "# Memories" not in attempt.prompt
            outputs = [first.final_result, second.final_result]
            assert outputs[0]["used_reports"] == outputs[1]["used_reports"]
            assert [output["memory_count"] for output in outputs] == [1, 0]
            assert outputs[1]["audience"][0]["memory_ids"] == []

    asyncio.run(main())


def test_missing_data_is_named_and_nothing_is_made_up(database: Settings) -> None:
    model = Model(FULL, CALENDAR)

    async def main() -> None:
        async with strategy_app(database, model=model) as app:
            user_id, _ = await create_creator(app)
            output = (await plan(app, user_id)).final_result
            assert output["trending_topics"] == output["competitor_patterns"] == []
            assert output["platform_recommendations"] == output["used_reports"] == []
            assert output["posting_times"] == []
            missing = " ".join(output["missing_data"])
            for part in (
                "There are no researched trends of the last 30 days.",
                "There is no recent research about competitors.",
                "No YouTube account is connected",
                "No Instagram account is connected",
                "too few comparable posts on YouTube",
            ):
                assert part in missing
            for text in output["missing_data"][:4]:
                assert text in model.prompts[0]

    asyncio.run(main())


def test_an_empty_profile_is_not_enough(database: Settings) -> None:
    model = Model()

    async def main() -> None:
        async with strategy_app(database, model=model) as app:
            result = await app.executor.start(await app.create_creator(), REQUEST)
            assert result.status == RunStatus.FAILED
            assert "Add at least a niche" in result.error

    asyncio.run(main())
    assert model.requests == []


def test_old_reports_are_left_out_or_named(database: Settings) -> None:
    instagram = FakeInstagram()

    async def main() -> None:
        async with strategy_app(database, *SOURCES, FULL, CALENDAR, instagram=instagram) as app:
            user_id, profile_id = await create_creator(app, primary_platforms=["instagram", "youtube"])
            await analytics_flow.connect(app, user_id, instagram)
            await do(app, user_id, "trend_research")
            await do(app, user_id, "analytics")
            await app.execute("UPDATE research_reports SET created_at = now() - interval '40 days' WHERE creator_profile_id = :id", id=profile_id)
            output = (await plan(app, user_id)).final_result
            assert [item["report_type"] for item in output["used_reports"]] == ["analytics"]
            assert output["trending_topics"] == []
            assert "The newest analytics of Instagram are from" in output["limitations"][0]

    asyncio.run(main())


def test_findings_without_their_sources_are_left_out(database: Settings) -> None:
    async def main() -> None:
        async with strategy_app(database, *SOURCES[:2], FULL, CALENDAR) as app:
            user_id, profile_id = await create_creator(app)
            await do(app, user_id, "trend_research")
            # The findings rest on YouTube, whose data may be kept for 28 days.
            await app.execute("UPDATE research_reports SET created_at = now() - interval '29 days' WHERE creator_profile_id = :id", id=profile_id)
            output = (await plan(app, user_id)).final_result
            assert output["trending_topics"] == []
            assert "their sources were removed" in output["limitations"][0]

    asyncio.run(main())


def test_consent_is_needed_for_stored_numbers_too(database: Settings) -> None:
    google = FakeGoogle()
    model = Model(*SOURCES[2:], FULL, CALENDAR)

    async def main() -> None:
        async with strategy_app(database, model=model, google=google) as app:
            user_id, _ = await create_creator(app)
            account_id = await analytics_flow.connect(app, user_id, google)
            await do(app, user_id, "analytics")
            await app.execute("UPDATE social_accounts SET data_consent_at = NULL WHERE id = :id", id=account_id)
            await plan(app, user_id)

    asyncio.run(main())
    assert "MY LONG TITLE" not in model.prompts[-1]


def test_production_shows_no_calculations_without_approval(database: Settings) -> None:
    google = FakeGoogle()
    model = Model(*SOURCES[2:], FULL, CALENDAR)

    async def main() -> None:
        async with strategy_app(database, model=model, google=google) as app:
            user_id, _ = await create_creator(app)
            await analytics_flow.connect(app, user_id, google)
            await do(app, user_id, "analytics")
            app.services.analytics._settings.app_env = "production"
            await plan(app, user_id)

    asyncio.run(main())
    assert "our_calculations" in model.prompts[2]
    assert "our_calculations" not in model.prompts[-1]
    assert "platform_values" in model.prompts[-1]


def test_stored_totals_are_used_when_no_report_has_them(database: Settings) -> None:
    google = FakeGoogle()
    model = Model(FULL, CALENDAR)

    async def main() -> None:
        async with strategy_app(database, model=model, google=google) as app:
            user_id, profile_id = await create_creator(app)
            account_id = await analytics_flow.connect(app, user_id, google)
            now = datetime.now(UTC)
            async with app.infrastructure.session_factory() as session:
                item = ContentItem(
                    creator_profile_id=profile_id,
                    social_account_id=account_id,
                    platform=Platform.YOUTUBE,
                    content_type=ContentType.VIDEO,
                    status=ContentStatus.PUBLISHED,
                    title="STORED TITLE",
                    published_at=now - timedelta(days=90),
                    platform_content_id="old",
                )
                item.metrics = [
                    ContentMetric(captured_at=now - timedelta(days=n), views=1000 * n)
                    for n in (3, 2, 5)
                ]
                session.add(item)
                await session.commit()
            result = await plan(app, user_id)
            output = result.final_result
            assert any("only the last stored totals" in text for text in output["missing_data"])
            [advice] = output["platform_recommendations"]
            assert advice["evidence"] == ["d1"]
            evidence = await evidence_of(app, profile_id, output["report_id"])
            [data] = evidence["d1"]["data"]
            assert data["raw"] == {"views": 2000} and data["name"] == "STORED TITLE"
            assert await app.services.analytics.disconnect(profile_id, account_id)
            evidence = await evidence_of(app, profile_id, output["report_id"])
            assert evidence["d1"]["data"] == [{"expired": True}]

    asyncio.run(main())
    prompt = model.prompts[0]
    assert "STORED TITLE" in prompt and '"views": 2000' in prompt and "5000" not in prompt


def test_other_creators_data_is_never_used(database: Settings) -> None:
    google = FakeGoogle()
    model = Model(*SOURCES, FULL, CALENDAR)

    async def main() -> None:
        async with strategy_app(database, model=model, google=google) as app:
            other_id, _ = await create_creator(app, niche="OTHER NICHE")
            await analytics_flow.connect(app, other_id, google)
            await do(app, other_id, "trend_research")
            await do(app, other_id, "analytics")
            user_id, profile_id = await create_creator(app)
            output = (await plan(app, user_id)).final_result
            assert output["used_reports"] == []
            async with app.infrastructure.session_factory() as session:
                stranger = uuid.uuid4()
                assert await strategy_reports.get_strategy(session, stranger, UUID(output["report_id"])) is None
                assert await strategy_reports.list_strategies(session, stranger, limit=9, offset=0) == ([], 0)
                # Not even with a reference to it.
                other = await session.scalar(select(ResearchReport).where(ResearchReport.creator_profile_id != profile_id, ResearchReport.report_type == ReportType.ANALYTICS))
                reference = {"label": "d1", "report_id": str(other.id), "source_label": "d1"}
                [found] = await strategy_reports.find_evidence(session, profile_id, [reference], 28)
                assert found["data"] == [{"label": "d1", "expired": True}]

    asyncio.run(main())
    for text in ("OTHER NICHE", "MY LONG TITLE", "Agents"):
        assert text not in model.prompts[-1]


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        ([{"summary": "x"}], "LLMInvalidOutputError"),
        ([STRATEGY, {"entries": []}], "AgentOutputError"),
        ([STRATEGY, {"entries": [entry(1, reason="a\x00b")]}], "AgentOutputError"),
    ],
)
def test_a_failed_strategy_leaves_an_error_and_no_report(
    database: Settings, answers: list[Any], code: str
) -> None:
    async def main() -> None:
        async with strategy_app(database, *answers) as app:
            user_id, profile_id = await create_creator(app)
            result = await app.executor.start(user_id, REQUEST)
            assert result.status == RunStatus.FAILED
            assert [error.code for error in result.errors] == [code]
            [attempt] = await app.attempts(result.workflow_id)
            assert attempt.status == RunStatus.FAILED
            # What was paid for is recorded.
            assert (attempt.input_tokens or 0) == 10 * (len(answers) if code == "AgentOutputError" else 0)
            async with app.infrastructure.session_factory() as session:
                assert (await strategy_reports.list_strategies(session, profile_id, limit=9, offset=0))[1] == 0

    asyncio.run(main())


def test_reading_the_inputs_takes_few_queries(database: Settings) -> None:
    google, instagram = FakeGoogle(), FakeInstagram()

    async def main() -> None:
        async with strategy_app(database, *SOURCES, FULL, CALENDAR, google=google, instagram=instagram) as app:
            user_id, _ = await create_creator(app)
            for fake in (google, instagram):
                await analytics_flow.connect(app, user_id, fake)
            await do(app, user_id, "trend_research")
            await do(app, user_id, "analytics")
            statements: list[str] = []

            def count(_: Any, __: Any, statement: str, *___: Any) -> None:
                if "creator_memories" in statement or "research_reports" in statement or "social_accounts" in statement or "content_items" in statement:
                    statements.append(statement)

            engine = app.infrastructure.engine.sync_engine
            event.listen(engine, "before_cursor_execute", count)
            await plan(app, user_id)
            event.remove(engine, "before_cursor_execute", count)
            reads = [item for item in statements if item.startswith("SELECT")]
            # Accounts, memories with their number, two kinds of reports, and content.
            # Saving looks whether the report exists.
            assert len(reads) == 7, reads

    asyncio.run(main())


# The API


URL = "/api/v1/strategy"


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> Model:
    """What the application uses, if this comes before `api`."""
    model = Model(STRATEGY, CALENDAR, STRATEGY, CALENDAR)
    monkeypatch.setattr(main, "LLMService", lambda _: llm_service("openai", model))
    return model


def test_generating_listing_and_reading(model: Model, api: TestClient) -> None:
    creator, stranger = log_in_for_real(api), log_in_for_real(api)
    profile = {"name": "Nia", "niche": "Home cooking", "target_audience": "Working parents"}
    assert api.put("/api/v1/creator/profile", json=profile, **creator).status_code == 200
    ids = []
    for name in ("strategy", "strategy_without_memory"):
        started = api.post(f"{URL}/generate", json={"agent_name": name}, **creator)
        assert started.status_code == 202, started.text
        result = follow(api, started.json()["workflow_id"], **creator)
        assert result["status"] == "succeeded", result
        ids.append((started.json()["workflow_id"], result["final_result"]["report_id"]))

    page = api.get(f"{URL}/reports", **creator).json()
    assert (page["total"], page["limit"], page["offset"]) == (2, 20, 0)
    # Most recent first.
    assert [(item["workflow_id"], item["id"]) for item in page["items"]] == ids[::-1]
    assert page["items"][0]["agent_name"] == "strategy_without_memory"
    second = api.get(f"{URL}/reports", params={"limit": 1, "offset": 1}, **creator).json()
    assert second["items"] == page["items"][1:] and second["total"] == 2
    assert api.get(f"{URL}/reports", params={"limit": 0}, **creator).status_code == 422

    workflow_id, report_id = ids[0]
    path = f"{URL}/reports/{report_id}"
    report = api.get(path, **creator).json()
    assert (report["workflow_id"], report["agent_name"]) == (workflow_id, "strategy")
    assert len(report["strategy"]["calendar"]) == 7
    assert report["evidence"][0]["kind"] == "niche"
    assert "## Calendar" in report["content"]
    assert report["metrics"] == {}

    # Another creator's report looks like a missing one.
    hidden = api.get(path, **stranger)
    assert hidden.status_code == 404
    assert hidden.json() == api.get(f"{URL}/reports/{uuid.uuid4()}", **stranger).json()
    assert api.get(f"{URL}/reports", **stranger).json()["items"] == []
    assert api.get(path).status_code == api.get(f"{URL}/reports").status_code == 401
    assert api.get(f"{URL}/reports/x", **creator).status_code == 422
    assert api.get(f"/api/v1/analytics/reports/{report_id}", **creator).status_code == 404


def test_unfinished_reports_are_not_shown(api: TestClient) -> None:
    creator = log_in_for_real(api)
    profile_id = UUID(api.get("/api/v1/creator/profile", **creator).json()["id"])
    ids = [uuid.uuid4(), uuid.uuid4()]

    async def save() -> None:
        async with main.app.state.infrastructure.session_factory() as session:
            for id, status in zip(ids, (RunStatus.RUNNING, RunStatus.CANCELLED), strict=True):
                agent_run = AgentRun(creator_profile_id=profile_id, agent_name="strategy", status=status)
                session.add(agent_run)
                await session.flush()
                session.add(
                    ResearchReport(
                        id=id, creator_profile_id=profile_id, agent_run_id=agent_run.id,
                        report_type=ReportType.STRATEGY, title="x", content="x", sources=[],
                    )
                )
            await session.commit()

    api.portal.call(save)
    assert api.get(f"{URL}/reports", **creator).json()["total"] == 0
    for id in ids:
        assert api.get(f"{URL}/reports/{id}", **creator).status_code == 404
