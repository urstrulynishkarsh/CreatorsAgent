"""Tests of the agent interface, the registry, and the rules for saved data."""

import asyncio
from decimal import Decimal
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from app.agents.base.base_agent import BaseAgent
from app.agents.exceptions import AgentNotFoundError, AgentRegistrationError
from app.agents.registry import AgentRegistry
from app.agents.state import check_output
from app.llm.schemas import LLMResponse, TokenUsage
from app.main import create_registry
from app.schemas.workflows import WorkflowRequest
from app.services.agent_runs import summarize
from tests.workflows import NO_SERVICES, make_agent, make_registry


def test_agents_are_found_by_name_capability_and_task_type() -> None:
    first = make_agent(name="first")
    second = make_agent(name="second", capabilities=frozenset({"singing"}))
    registry = make_registry(first, second)

    assert registry.get("second") is second
    assert registry.find_by_capability("singing") == [second]
    assert registry.find_by_task_type("greet") == [first, second]
    assert registry.find_by_task_type("unknown") == []
    assert registry.select("greet") is first
    assert registry.select("greet", "second") is second


def test_a_missing_agent_is_an_error() -> None:
    registry = make_registry(make_agent())

    with pytest.raises(AgentNotFoundError):
        registry.get("unknown")
    with pytest.raises(AgentNotFoundError):
        registry.select("unknown")
    with pytest.raises(AgentNotFoundError):  # It exists, but not for this task.
        registry.select("unknown", "greeter")


def test_a_name_can_be_registered_only_once() -> None:
    original = make_agent()
    registry = make_registry(original)

    with pytest.raises(AgentRegistrationError, match="already registered"):
        registry.register(make_agent())
    assert registry.all() == [original]


@pytest.mark.parametrize(
    "attributes",
    [
        {"agent_name": ""},
        {"agent_name": "Has Spaces"},
        {"agent_name": "x" * 101},
        {"description": ""},
        {"capabilities": frozenset()},
        {"task_types": frozenset()},
        {"task_types": "greet"},
        {"max_retries": 6},
        {"max_retries": -1},
        {"timeout_seconds": 0},
    ],
)
def test_invalid_agents_are_refused(attributes: dict[str, Any]) -> None:
    with pytest.raises(AgentRegistrationError):
        AgentRegistry().register(make_agent(**attributes))


def test_a_class_cannot_be_registered_instead_of_an_instance() -> None:
    with pytest.raises(AgentRegistrationError):
        AgentRegistry().register(type(make_agent()))


def test_execute_is_required_and_the_rest_has_defaults() -> None:
    with pytest.raises(TypeError, match="execute"):
        type("Incomplete", (BaseAgent,), {})()
    assert asyncio.run(make_agent().health_check(NO_SERVICES)) is True


def test_the_agents_of_the_application_are_valid() -> None:
    assert [agent.agent_name for agent in create_registry().all()] == [
        "echo",
        "trend_research",
        "trend_research_without_memory",
        "analytics",
        "analytics_without_memory",
        "strategy",
        "strategy_without_memory",
        "video_intelligence",
        "video_intelligence_transcript_only",
    ]


def test_analytics_can_be_compared_with_and_without_memory() -> None:
    registry = create_registry()
    without = "analytics_without_memory"
    assert registry.select("analytics").agent_name == "analytics"
    assert registry.select("analytics", without).agent_name == without
    assert registry.select(without).agent_name == without


@pytest.mark.parametrize(
    "output",
    [
        {"text": SecretStr("x")},
        {"text": "a\x00b"},
        {"score": float("nan")},
        {"nested": [{"API-Key": "x"}]},
        {"access_token": "x"},
        {"text": "x" * 200_001},
    ],
)
def test_output_that_must_not_be_saved_is_refused(output: dict[str, Any]) -> None:
    with pytest.raises((ValueError, TypeError)):
        check_output(output)


def test_ordinary_output_is_accepted() -> None:
    check_output({"input_tokens": 5, "titles": ["A", "B"], "note": None})


@pytest.mark.parametrize(
    "values",
    [{"user_id": "x"}, {"creator_profile_id": "x"}, {"user_request": " "}, {"user_request": "\x00"}],
)
def test_invalid_requests_are_refused(values: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        WorkflowRequest(**{"user_request": "Hi", "task_type": "greet"} | values)


def response(usage: TokenUsage | None, cost: str | None) -> LLMResponse:
    return LLMResponse(
        text="secret answer",
        provider="ollama",
        model="exact-model",
        usage=usage,
        duration_ms=1,
        finish_reason=None,
        request_id="1",
        provider_request_id=None,
        estimated_cost_usd=Decimal(cost) if cost else None,
    )


def test_model_calls_are_added_up() -> None:
    usage = TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15)

    assert summarize([]) == {}
    assert summarize([("A", response(usage, "0.5")), ("B", response(usage, "0.25"))]) == {
        "prompt": "A\n\n---\n\nB",
        "model_version": "exact-model",
        "input_tokens": 20,
        "output_tokens": 10,
        "cost_usd": Decimal("0.75"),
    }


def test_a_total_with_an_unknown_part_is_unknown() -> None:
    usage = TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15)
    totals = summarize([("A", response(usage, "0.5")), ("B", response(None, None))])

    assert totals["input_tokens"] is None
    assert totals["output_tokens"] is None
    assert totals["cost_usd"] is None
