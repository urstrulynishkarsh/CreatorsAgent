"""The strategy agents, their evidence, and their endpoints, without any service."""

import asyncio
import json
import logging
import uuid
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from app.agents import strategy as strategy_module
from app.agents.base.base_agent import (
    AgentContext,
    AgentResult,
    AgentServices,
    AgentTask,
    BaseAgent,
)
from app.agents.exceptions import AgentOutputError
from app.agents.executor import WorkflowExecutor
from app.agents.orchestration.checkpoint import create_serializer
from app.agents.strategy import StrategyAgent, StrategyWithoutMemoryAgent
from app.api import workflows as workflows_api
from app.config import get_settings
from app.dependencies import (
    get_infrastructure,
    get_session,
    get_workflows,
    require_authenticated_user,
)
from app.llm.exceptions import LLMInvalidOutputError, LLMNotConfiguredError
from app.main import app, create_registry
from app.models.enums import Platform
from app.schemas.strategy import (
    Basis,
    CalendarDraft,
    StrategyDraft,
    StrategyRequest,
    StrategyResult,
)
from app.services.rate_limit import RateLimit
from app.strategy.calendar import (
    calendar_days,
    find_posting_windows,
    is_repeated,
    weekday,
)
from app.strategy.evidence import StrategyFilter
from app.strategy.inputs import Inputs
from tests.conftest import FakeRedis
from tests.llm import FakeProvider, llm_service, llm_settings
from tests.strategy import (
    CALENDAR,
    MEMORY,
    MEMORY_ID,
    STRATEGY,
    entry,
    make_inputs,
    point,
    post,
)
from tests.workflows import FakeRunStore, make_agent, make_registry

REQUEST = "Plan my week"
DAYS = [date(2027, 1, 1) + timedelta(days=n) for n in range(7)]


# Registration


def test_both_agents_are_registered() -> None:
    registry = create_registry()

    assert isinstance(registry.select("strategy"), StrategyAgent)
    assert registry.select("strategy").agent_name == "strategy"
    for task_type in ("strategy", "strategy_without_memory"):
        agent = registry.select(task_type, "strategy_without_memory")
        assert isinstance(agent, StrategyWithoutMemoryAgent)
    assert registry.find_by_capability("calendar")
    # They only suggest: nothing leaves this application.
    assert not registry.get("strategy").requires_approval


def test_the_two_agents_differ_only_in_memories() -> None:
    own = {"agent_name", "description", "task_types", "uses_memories"}
    changed = {k for k in vars(StrategyWithoutMemoryAgent) if not k.startswith("_")}

    assert StrategyWithoutMemoryAgent.__bases__ == (StrategyAgent,)
    assert changed == own
    assert (StrategyAgent.uses_memories, StrategyWithoutMemoryAgent.uses_memories) == (
        True,
        False,
    )


# Evidence


def statement(text: str, *evidence: str, **inputs: Any) -> tuple[list[Any], list[str]]:
    """Check one statement of the summary."""
    draft = STRATEGY | {"summary": [{"text": text, "evidence": list(evidence)}]}
    checked = StrategyFilter(make_inputs(**inputs), REQUEST)
    empty = {name: [] for name in STRATEGY} | {"summary": draft["summary"]}
    result = checked.strategy(StrategyDraft.model_validate(empty))
    return result["summary"], checked.limitations


def part(name: str, *items: dict[str, Any], **inputs: Any) -> tuple[list[Any], list[str]]:
    """Check only this part of a strategy."""
    checked = StrategyFilter(make_inputs(**inputs), REQUEST)
    draft = {key: [] for key in STRATEGY} | {name: list(items)}
    return checked.strategy(StrategyDraft.model_validate(draft))[name], checked.limitations


def test_suggestions_keep_only_real_evidence_and_say_what_kind_it_is() -> None:
    checked = StrategyFilter(make_inputs(), REQUEST)
    result = checked.strategy(StrategyDraft.model_validate(STRATEGY))

    first, second = result["pillars"]
    assert (first.evidence, first.memory_ids) == (["p2"], [MEMORY_ID])
    assert first.basis == [Basis.PROFILE, Basis.MEMORY]
    assert second.basis == [Basis.PROFILE]
    # Trends need a trend, and competitors a finding about them.
    assert [item.topic for item in result["trending_topics"]] == ["One-pot meals"]
    assert result["trending_topics"][0].basis == [Basis.PUBLIC_RESEARCH]
    assert [item.evidence for item in result["competitor_patterns"]] == [["t2"]]
    assert checked.limitations == [
        "Statements left out because no data supports them: 3."
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Your videos had 1234 views.",
        "You gained 12 subscribers.",
        "Shorts get 30% more.",
        "Shorts get 3x more.",
        "Repeat MY LONG TITLE OF IT soon.",
        "See https://example.com",
        f"You said: {MEMORY}",
        " ",
    ],
)
def test_invented_numbers_and_copies_are_dropped(text: str) -> None:
    kept, limitations = statement(text, "d1", "m1")

    assert kept == []
    assert "wrote numbers, titles, or links itself: 1" in limitations[0]


def test_small_numbers_are_allowed_only_in_advice_and_never_as_results() -> None:
    advice = STRATEGY["platform_recommendations"][0]
    for action, is_kept in (
        ("Post 2 Shorts a week.", True),
        ("Get 45 comments on each video.", False),
        ("Aim for 5000 minutes.", False),
    ):
        kept, _ = part("platform_recommendations", advice | {"action": action})
        assert bool(kept) == is_kept, action
    assert statement("Do 3 things.", "p1")[0] == []


def test_numbers_that_the_creator_stated_can_be_repeated() -> None:
    kept, limitations = statement("Grow to 50,000 subscribers.", "p3")
    assert len(kept) == 1 and limitations == []


@pytest.mark.parametrize(
    ("text", "wrong", "right"),
    [
        ("Air fryers are trending.", "p1", "t1"),
        ("One-pot meals are popular right now.", "d1", "t1"),
        ("This topic is currently popular.", "p2", "t1"),
        ("Everyone is talking about it.", "p1", "t1"),
        ("One-pot meals are a growing trend.", "p1", "t1"),
        ("Competitors use loud music.", "m1", "t2"),
        ("Your most successful videos are Shorts.", "p1", "d1"),
        ("Shorts perform best for you.", "p1", "d1"),
        ("Your analytics show loyal viewers.", "t1", "d1"),
    ],
)
def test_claims_need_the_right_kind_of_evidence(text: str, wrong: str, right: str) -> None:
    kept, limitations = statement(text, wrong)
    assert kept == []
    assert limitations == [
        "Suggestions left out because they claim a trend or a result without evidence of"
        " it: 1."
    ]
    assert len(statement(text, wrong, right)[0]) == 1


@pytest.mark.parametrize(
    "text",
    [
        "Post at 18:00.",
        "Publish your videos around 6 pm.",
        "Upload in the evening.",
        "Share it on Friday evening.",
        "Schedule posts for early morning.",
        "Go live at 19h.",
        "Evenings are the best time to upload.",
    ],
)
def test_the_model_cannot_say_when_to_post(text: str) -> None:
    kept, limitations = statement(text, "d1")
    assert kept == []
    assert "they name a time to post" in limitations[0]


@pytest.mark.parametrize(
    "text",
    [
        "Post quick recipes for busy evenings.",
        "Show a morning routine.",
        "Share what you eat in the evening.",
        "Your audience of parents aged 25 to 40 wants reliable meals.",
        "Working toward 50,000 subscribers needs a repeatable format.",
        "Reuse each long video as a Short to save time.",
    ],
)
def test_ordinary_texts_are_kept(text: str) -> None:
    assert statement(text, "p1") == statement(text, "p1", "p99")
    assert len(statement(text, "p1")[0]) == 1


def test_accounts_are_never_mixed() -> None:
    kept, limitations = statement("Both accounts grow.", "d1", "d2")
    assert kept == [] and "compare different accounts" in limitations[0]

    # Data of another platform is no evidence about this one.
    advice = STRATEGY["platform_recommendations"][0] | {"evidence": ["d1", "d2"]}
    assert part("platform_recommendations", advice)[0][0].evidence == ["d1"]
    assert part("platform_recommendations", advice | {"evidence": ["d2"]})[0] == []


def test_formats_and_platforms_must_fit() -> None:
    advice = STRATEGY["formats"][0]
    assert part("formats", advice, advice)[0] == part("formats", advice)[0]
    kept, limitations = part("formats", advice | {"format": "reel"})
    assert kept == [] and "do not fit the platform" in limitations[0]
    assert part("formats", advice, platforms={Platform.INSTAGRAM})[0] == []
    # Nobody knows where the creator is active.
    assert part("formats", advice, platforms=set())[0]


@pytest.mark.parametrize(("posts", "is_kept"), [(0, False), (1, True), (21, True), (500, False)])
def test_the_frequency_must_be_possible(posts: int, is_kept: bool) -> None:
    advice = STRATEGY["posting_frequency"][0] | {"posts_per_week": posts}
    assert bool(part("posting_frequency", advice)[0]) == is_kept


def test_topics_to_avoid_are_no_subjects() -> None:
    pillar = STRATEGY["pillars"][1]
    kept, limitations = part("pillars", pillar | {"name": "Why crash diets work"})
    assert kept == [] and "topics that you avoid: 1" in limitations[0]
    assert part("pillars", pillar | {"reason": "It is healthier than crash diets."})[0]


# The calendar


def plan(*entries: dict[str, Any], **inputs: Any) -> tuple[list[Any], list[str]]:
    given = make_inputs(**inputs)
    checked = StrategyFilter(given, REQUEST)
    pillars = checked.strategy(StrategyDraft.model_validate(STRATEGY))["pillars"]
    checked = StrategyFilter(given, REQUEST)
    windows = find_posting_windows(given.points, given.timezone)
    draft = CalendarDraft.model_validate({"entries": entries})
    return checked.calendar(draft, DAYS, pillars, windows), checked.limitations


def test_a_week_has_real_dates_and_all_details() -> None:
    kept, limitations = plan(*reversed(CALENDAR["entries"]))

    assert [item.date for item in kept] == DAYS
    assert [item.weekday for item in kept][:2] == ["Friday", "Saturday"]
    assert limitations == []
    first = kept[0]
    assert (first.pillar, first.format, first.evidence) == (
        "Quick dinners",
        "short",
        ["p2", "t1"],
    )
    assert first.basis == [Basis.PUBLIC_RESEARCH, Basis.PROFILE]
    assert first.posting_time is None


def test_repeated_topics_and_hooks_are_dropped() -> None:
    kept, limitations = plan(
        entry(1),
        entry(2, topic="Quick lentil soup without soaking"),
        entry(3, hook=entry(1)["hook"].upper()),
        entry(1, platform="instagram", format="reel"),
        entry(4),
    )
    assert [item.date for item in kept] == [DAYS[0], DAYS[3]]
    assert limitations == [
        "Suggestions left out because they repeat another topic of the calendar: 3."
    ]


@pytest.mark.parametrize(
    "values",
    [{"day": 0}, {"day": 8}, {"pillar": "Invented"}, {"format": "carousel"}],
)
def test_entries_must_fit_the_week_and_the_strategy(values: dict[str, Any]) -> None:
    kept, limitations = plan(entry(1) | values)
    assert kept == [] and "do not fit the platform" in limitations[0]


def test_a_day_has_one_post_for_each_platform() -> None:
    kept, _ = plan(
        entry(1),
        entry(1, topic="Something else entirely", hook="New."),
        entry(1, topic="Baking bread", hook="Bread!", platform="instagram", format="reel"),
        entry(2, pillar=" quick  DINNERS "),
    )
    assert [(item.date, item.platform) for item in kept] == [
        (DAYS[0], "youtube"),
        (DAYS[0], "instagram"),
        (DAYS[1], "youtube"),
    ]
    assert kept[2].pillar == "Quick dinners"


def test_similar_topics_are_recognized() -> None:
    assert is_repeated("How to cook rice", ["Cook the rice"])
    assert is_repeated("AI", ["ai"])
    assert not is_repeated("AI agents for email", ["AI agents for video editing"])
    assert not is_repeated("Lentil soup", [])


def test_the_calendar_starts_tomorrow_where_the_creator_lives() -> None:
    now = datetime.now(UTC)
    for name, hours in (("UTC", 0), ("Pacific/Kiritimati", 14)):
        days = calendar_days(name)
        assert days[0] == (now + timedelta(hours=hours)).date() + timedelta(days=1)
        assert len(days) == 7 and days[-1] - days[0] == timedelta(days=6)
    assert weekday(date(2026, 12, 31)) == "Thursday"


# Times to post


def labelled(*points: Any) -> dict[str, Any]:
    return {f"d{n}": item for n, item in enumerate(points, start=1)}


def test_a_time_to_post_comes_from_the_creators_own_posts() -> None:
    # 13:30 in UTC is 19:00 in India.
    points = labelled(*[post(13, 1000)] * 5, *[post(4, 300)] * 5, post(20, 99999))
    window = find_posting_windows(points, "Asia/Kolkata")[Platform.INSTAGRAM]

    assert (window.start, window.end, window.timezone) == ("18:00", "21:00", "Asia/Kolkata")
    # The single post at another time decides nothing.
    assert set(window.evidence) == {f"d{n}" for n in range(1, 11)}

    kept, _ = plan(
        entry(1, platform="instagram", format="reel"), entry(2), points=points
    )
    assert kept[0].posting_time == window
    assert kept[1].posting_time is None


@pytest.mark.parametrize(
    "points",
    [
        [],
        [post(13, 1000)] * 20,  # Nothing to compare with.
        [post(13, 1000)] * 4 + [post(4, 300)] * 5,  # Too few.
        [post(13, 1000)] * 5 + [post(4, 950)] * 5,  # Too similar.
        [post(13, 0)] * 5 + [post(4, 0)] * 5,
        [post(13, 1000, days_ago=3)] * 5 + [post(4, 300)] * 5,  # Too new.
        # Only totals of views, as in content_metrics.
        [point(raw={"views": 5}, raw_is_total=True)] * 10,
        # A period that does not include the publication.
        [point(period={"start": date.today(), "end": date.today()})] * 10,
        # Two accounts are not mixed.
        [post(13, 1000)] * 5 + [post(4, 300, account_id=uuid.uuid4())] * 5,
    ],
)
def test_without_enough_data_there_is_no_time_to_post(points: list[Any]) -> None:
    assert find_posting_windows(labelled(*points), "UTC") == {}


# The agent


class Model(FakeProvider):
    def __init__(self, *answers: Any) -> None:
        super().__init__("openai")
        self.answers = [json.dumps(answer) for answer in answers]

    async def __call__(self, request: Any) -> Any:
        self.text = self.answers.pop(0)
        return await super().__call__(request)

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]


class FakeSession:
    async def close(self) -> None:
        return None


class Runs:
    """Runs agents with these inputs, and keeps what they save."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.saved: list[Any] = []
        self.inputs = make_inputs()
        self.may_calculate = True

        async def read(agent: StrategyAgent, _: AgentContext) -> Inputs:
            if not agent.uses_memories:
                self.inputs.memories = {}
            return self.inputs

        async def save(session: Any, run_id: Any, report: Any) -> None:
            self.saved.append(report)

        monkeypatch.setattr(StrategyAgent, "_read_inputs", read)
        monkeypatch.setattr(strategy_module.research_reports, "save_report", save)

    def services(self, model: Model, **settings: Any) -> AgentServices:
        @asynccontextmanager
        async def session() -> Any:
            yield FakeSession()

        analytics = SimpleNamespace(may_calculate=lambda _: self.may_calculate)
        return AgentServices(llm_service("openai", model, **settings), session, None, analytics, None)

    def run(
        self, model: Model, agent: BaseAgent | None = None, **settings: Any
    ) -> tuple[AgentResult, AgentContext]:
        ids = [uuid.uuid4() for _ in range(5)]
        context = AgentContext(*ids, services=self.services(model, **settings))
        task = AgentTask("strategy", REQUEST, [], [])
        return asyncio.run((agent or StrategyAgent()).execute(task, context)), context


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch) -> Runs:
    return Runs(monkeypatch)


def test_a_strategy_is_complete_and_refers_to_its_evidence(runs: Runs) -> None:
    model = Model(STRATEGY, CALENDAR)
    result, context = runs.run(model)

    output = StrategyResult.model_validate(result.output)
    for name in STRATEGY:
        assert getattr(output, name), name
    assert output.report_id == context.task_id
    assert len(output.calendar) == 7 and output.days_without_content == []
    assert output.calendar_end - output.calendar_start == timedelta(days=6)
    assert output.memory_count == 1
    assert output.missing_data == [
        "There are too few comparable posts on YouTube, or their results are too"
        " similar, to recommend a time to post."
    ]

    [report] = runs.saved
    assert (report.id, report.report_type) == (context.task_id, "strategy")
    # Only what is used, and only where it is kept.
    assert [item["label"] for item in report.sources] == ["p1", "p2", "t1", "t2"]
    assert report.sources[2]["source_labels"] == ["s1"]
    for text in (
        "## Calendar",
        "**One-pot meals:** They save time. (based on public research) [t1]",
        "(based on your profile, memories) [p2]",
        "Time: No recommendation, because the data shows none",
        "These are suggestions of a language model.",
    ):
        assert text in report.content


def test_the_model_gets_everything_but_the_record_does_not(runs: Runs) -> None:
    model = Model(STRATEGY, CALENDAR)
    result, context = runs.run(model)

    prompts = [body["messages"][-1]["content"] for body in model.bodies]
    for prompt in prompts:
        for text in ("Home cooking", "One-pot meals", MEMORY, "MY LONG TITLE", "1234", REQUEST):
            assert text in prompt
    assert "Quick dinners" in prompts[1] and "Invented" not in prompts[1]

    recorded = "".join(prompt for prompt, _ in context.llm_calls)
    assert len(context.llm_calls) == 2
    assert f"memory {MEMORY_ID}" in recorded and "d1 of report" in recorded
    kept = recorded + json.dumps(result.output) + runs.saved[0].content + str(runs.saved[0].sources)
    for text in (MEMORY, "MY LONG TITLE", "1234"):
        assert text not in kept


def test_memories_are_the_only_difference_between_the_requests(runs: Runs) -> None:
    models = Model(STRATEGY, CALENDAR), Model(STRATEGY, CALENDAR)
    runs.run(models[0])
    result, _ = runs.run(models[1], StrategyWithoutMemoryAgent())

    memory = f'# Memories\nm1 "preference: {MEMORY}"\n\n'
    with_memory, without = (model.bodies for model in models)
    for body in with_memory:
        content = body["messages"][-1]["content"]
        assert memory in content
        body["messages"][-1]["content"] = content.replace(memory, "")
    # Also the instructions, the schema, the model, and its limits.
    assert with_memory == without
    assert result.output["memory_count"] == 0
    assert "memory" not in result.output["pillars"][0]["basis"]
    assert all(entry["memory_ids"] == [] for entry in result.output["calendar"])


def test_a_strategy_works_without_research_and_analytics(runs: Runs) -> None:
    runs.inputs = make_inputs(findings={}, points={}, memories={})
    runs.inputs.missing = ["There are no researched trends of the last 30 days."]
    model = Model(STRATEGY, CALENDAR)
    result, _ = runs.run(model)

    assert result.output["trending_topics"] == result.output["competitor_patterns"] == []
    assert result.output["missing_data"][0] == runs.inputs.missing[0]
    assert runs.inputs.missing[0] in model.bodies[0]["messages"][-1]["content"]
    assert "# Data" not in model.bodies[0]["messages"][-1]["content"]


def test_times_are_not_calculated_without_permission(runs: Runs) -> None:
    runs.inputs = make_inputs(
        points=labelled(*[post(13, 1000)] * 5, *[post(4, 300)] * 5)
    )
    assert runs.run(Model(STRATEGY, CALENDAR))[0].output["posting_times"]
    runs.may_calculate = False
    output = runs.run(Model(STRATEGY, CALENDAR))[0].output
    assert output["posting_times"] == []
    assert "YOUTUBE_DERIVED_METRICS_APPROVED" in output["limitations"][0]
    assert not any("too few" in text for text in output["missing_data"])


@pytest.mark.parametrize(
    ("answers", "error", "calls"),
    [
        ([{"summary": "x"}], LLMInvalidOutputError, 1),
        ([STRATEGY | {"pillars": []}], AgentOutputError, 1),
        ([STRATEGY, {"entries": [entry(1, evidence=["d99"])]}], AgentOutputError, 2),
        ([STRATEGY, {"entries": [entry(1, format="podcast")]}], LLMInvalidOutputError, 2),
        ([STRATEGY, {"entries": [entry(1, reason="a\x00b")]}], AgentOutputError, 2),
    ],
)
def test_unusable_answers_save_nothing(
    runs: Runs, answers: list[Any], error: type[Exception], calls: int
) -> None:
    model = Model(*answers)
    with pytest.raises(error):
        runs.run(model)
    assert runs.saved == [] and len(model.requests) == calls


def test_without_a_model_nothing_is_read(runs: Runs) -> None:
    with pytest.raises(LLMNotConfiguredError):
        runs.run(Model(), llm_model="")


def test_the_log_has_no_texts(
    runs: Runs, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        runs.run(Model(STRATEGY, CALENDAR))
    [record] = [r for r in caplog.records if r.getMessage() == "Strategy saved"]
    assert record.calendar_entries == 7
    logged = str([vars(r) for r in caplog.records if r.name.startswith("app.")])
    for text in (MEMORY, "Home cooking", "One-pot", REQUEST, "MY LONG TITLE"):
        assert text not in logged


# The endpoints


URL = "/api/v1/strategy"


@pytest.fixture
def guest() -> Iterator[TestClient]:
    async def tell(task: AgentTask, context: AgentContext) -> AgentResult:
        return AgentResult(output={"request": task.user_request})

    names = ("strategy", "strategy_without_memory")
    agents = [
        make_agent(tell, name=name, task_types=frozenset({"strategy"})) for name in names
    ]
    store = FakeRunStore()
    services = AgentServices(None, None, None, None, None)
    saver = InMemorySaver(serde=create_serializer())
    executor = WorkflowExecutor(make_registry(*agents), services, saver, runs=store)
    redis = FakeRedis()
    app.dependency_overrides |= {
        get_settings: lambda: llm_settings("ollama"),
        get_session: FakeSession,
        get_infrastructure: lambda: SimpleNamespace(redis=redis),
        get_workflows: lambda: executor,
    }
    with TestClient(app) as client:
        client.store = store
        yield client
        client.portal.call(executor.close)
    app.dependency_overrides.clear()


@pytest.fixture
def client(guest: TestClient) -> TestClient:
    user = SimpleNamespace(id=guest.store.user_id)
    app.dependency_overrides[require_authenticated_user] = lambda: user
    return guest


@pytest.mark.parametrize("name", ["strategy", "strategy_without_memory"])
def test_generating_starts_a_workflow(client: TestClient, name: str) -> None:
    started = client.post(f"{URL}/generate", json={"agent_name": name})

    assert started.status_code == 202, started.text
    assert started.json()["status"] == "running"
    [run] = client.store.workflows.values()
    assert str(run.id) == started.json()["workflow_id"]
    assert run.input == {
        "user_request": StrategyRequest().user_request,
        "task_type": "strategy",
        "agent_name": name,
    }


@pytest.mark.parametrize(
    "body",
    [
        {"user_id": str(uuid.uuid4())},
        {"creator_profile_id": str(uuid.uuid4())},
        {"agent_name": "echo"},
        {"user_request": ""},
        {"user_request": "a\x00b"},
    ],
)
def test_invalid_requests_are_refused(client: TestClient, body: dict[str, Any]) -> None:
    assert client.post(f"{URL}/generate", json=body).status_code == 422


def test_every_endpoint_needs_a_login(guest: TestClient) -> None:
    for response in (
        guest.post(f"{URL}/generate", json={}),
        guest.get(f"{URL}/reports"),
        guest.get(f"{URL}/reports/{uuid.uuid4()}"),
    ):
        assert response.status_code == 401


def test_generating_counts_as_a_workflow(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = RateLimit("workflow-test", attempts=2, window_seconds=60)
    monkeypatch.setattr(workflows_api, "START_PER_MINUTE", limit)

    codes = [client.post(f"{URL}/generate", json={}).status_code for _ in range(3)]
    assert codes == [202, 202, 429]


def test_a_profile_is_needed(client: TestClient) -> None:
    user = SimpleNamespace(id=uuid.uuid4())
    app.dependency_overrides[require_authenticated_user] = lambda: user
    assert client.post(f"{URL}/generate", json={}).status_code == 404
