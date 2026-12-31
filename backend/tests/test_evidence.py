"""Tests of the filter that every finding of a model has to pass."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from app.research.evidence import EvidenceFilter
from app.research.schemas import Source
from app.schemas.research import TrendAnalysis

SOURCES = {
    "s1": Source(
        provider="youtube",
        kind="video",
        url="https://www.youtube.com/watch?v=1",
        title="I Built an Agent in One Day",
        is_competitor=True,
        retrieved_at=datetime.now(UTC),
        statistics={"views": 1234567, "likes": 2026, "comments": 12},
    ),
    "s2": Source(
        provider="tavily",
        kind="page",
        url="https://news.example/",
        title="AI tools",
        retrieved_at=datetime.now(UTC),
    ),
}


def filtered(**values: Any) -> tuple[dict[str, Any], list[str]]:
    empty: dict[str, Any] = {
        "summary": {"description": "Fine.", "evidence": ["s1"]},
        "trends": [],
        "formats": [],
        "competitor_patterns": [],
        "ideas": [],
        "audience_signals": [],
        "suggested_keywords": [],
    }
    evidence = EvidenceFilter(SOURCES)
    analysis = TrendAnalysis.model_validate(empty | values)
    return evidence.apply(analysis, {"m1": uuid.UUID(int=1)}), evidence.limitations


@pytest.mark.parametrize("evidence", [[], ["s9"], ["https://news.example/"]])
@pytest.mark.parametrize(
    ("field", "finding"),
    [
        ("trends", {"topic": "x", "description": "x"}),
        ("formats", {"name": "x", "description": "x"}),
        ("competitor_patterns", {"description": "x"}),
        ("audience_signals", {"description": "x"}),
        (
            "ideas",
            {"title": "x", "format": "x", "angle": "x", "gap": "x", "memories": ["m1"]},
        ),
    ],
)
def test_every_kind_of_finding_needs_a_real_source(
    field: str, finding: dict[str, Any], evidence: list[str]
) -> None:
    good = finding | {"evidence": ["s1", "s9"]}
    result, limitations = filtered(**{field: [good, finding | {"evidence": evidence}]})

    [kept] = result[field]
    assert kept.evidence == ["s1"]
    assert limitations == ["Findings left out because no source supports them: 1."]


def test_a_summary_without_a_source_is_left_out() -> None:
    result, limitations = filtered(summary={"description": "x", "evidence": []})
    assert result["summary"] is None
    assert limitations


def test_a_pattern_of_competitors_needs_a_source_from_a_competitor() -> None:
    result, _ = filtered(competitor_patterns=[{"description": "x", "evidence": ["s2"]}])
    assert result["competitor_patterns"] == []


@pytest.mark.parametrize(
    "text",
    [
        "As in “i built an agent  in one day”.",
        "It has 1234567 views.",
        "It has 1,234,567 views.",
        "It has 1.234.567 views.",
        "See https://invented.example.",
        "See www.invented.example",
        "9" * 5000 + " and 1 234 567",
    ],
)
def test_findings_that_repeat_a_source_or_have_a_link_are_left_out(text: str) -> None:
    result, limitations = filtered(
        trends=[{"topic": "x", "description": text, "evidence": ["s1"]}],
        suggested_keywords=[text],
    )
    assert result["trends"] == []
    assert result["suggested_keywords"] == []
    assert "repeat" in limitations[0]


@pytest.mark.parametrize(
    "text", ["AI tools in 2026.", "12 steps.", "Building agents in a day.", "Top 10,000."]
)
def test_ordinary_words_and_numbers_are_kept(text: str) -> None:
    result, limitations = filtered(
        trends=[{"topic": "x", "description": text, "evidence": ["s1"]}]
    )
    assert len(result["trends"]) == 1
    assert limitations == []
