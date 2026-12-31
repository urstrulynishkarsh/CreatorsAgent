"""What a creator's data and a model's answers look like in the strategy tests."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from app.analytics.schemas import DataPoint
from app.models.enums import Platform
from app.strategy.inputs import COMPETITOR_PATTERN, TREND, Finding, Inputs

YOUTUBE_ID, INSTAGRAM_ID, REPORT_ID, MEMORY_ID = (UUID(int=n) for n in range(1, 5))
MEMORY = "MEMORY TEXT about hating listicles"
NOW = datetime.now(UTC)


def point(platform: Platform = Platform.YOUTUBE, **values: Any) -> DataPoint:
    is_youtube = platform == Platform.YOUTUBE
    defaults: dict[str, Any] = {
        "platform": platform,
        "account_id": YOUTUBE_ID if is_youtube else INSTAGRAM_ID,
        "kind": "content",
        "name": "MY LONG TITLE OF IT",
        "raw": {"engaged_views" if is_youtube else "reach": 1234},
        "raw_is_total": not is_youtube,
        "published_at": NOW - timedelta(days=20),
        "retrieved_at": NOW,
    }
    return DataPoint(**defaults | values)


def post(hour: int, reach: int, days_ago: int = 20, **values: Any) -> DataPoint:
    """An Instagram post that was published at this hour in UTC."""
    day = date(2026, 12, 1) - timedelta(days=days_ago)
    return point(
        Platform.INSTAGRAM,
        published_at=datetime(day.year, day.month, day.day, hour, 30, tzinfo=UTC),
        raw={"reach": reach},
        retrieved_at=datetime(2026, 12, 1, tzinfo=UTC),
        **values,
    )


def make_inputs(**values: Any) -> Inputs:
    """One of everything: p1 to p3, t1 and t2, d1 (YouTube), d2 (Instagram), and m1."""

    def finding(kind: str, text: str) -> Finding:
        return Finding(kind, text, REPORT_ID, NOW.date(), ["s1"])

    defaults: dict[str, Any] = {
        "timezone": "Asia/Kolkata",
        "topics_to_avoid": ["Crash diets"],
        "platforms": {Platform.YOUTUBE, Platform.INSTAGRAM},
        "facts": {
            "p1": ("niche", "Home cooking"),
            "p2": ("target_audience", "Working parents aged 25 to 40"),
            "p3": ("content_goals", ["Reach 50,000 subscribers"]),
        },
        "findings": {
            "t1": finding(TREND, "One-pot meals: Many cook in 1 pot."),
            "t2": finding(COMPETITOR_PATTERN, "They show no mistakes."),
        },
        "points": {"d1": point(), "d2": point(Platform.INSTAGRAM)},
        "memories": {"m1": (MEMORY_ID, f"preference: {MEMORY}")},
    }
    inputs = Inputs(**defaults | values)
    inputs.references = {
        label: {"basis": "profile", "kind": name}
        for label, (name, _) in inputs.facts.items()
    }
    inputs.references |= {
        label: {
            "basis": "public_research",
            "kind": item.kind,
            "finding": item.text,
            "report_id": str(REPORT_ID),
            "source_labels": item.sources,
        }
        for label, item in inputs.findings.items()
    }
    inputs.references |= {
        label: {
            "basis": "own_data",
            "kind": item.kind,
            "report_id": str(REPORT_ID),
            "source_label": label,
        }
        for label, item in inputs.points.items()
    }
    return inputs


STRATEGY: dict[str, Any] = {
    "summary": [{"text": "Show quick family meals.", "evidence": ["p1", "p2"]}],
    "audience": [{"text": "Parents who have little time.", "evidence": ["p2", "m1"]}],
    "pillars": [
        {
            "name": "Quick dinners",
            "description": "Meals for busy evenings.",
            "reason": "The audience has little time.",
            "evidence": ["p2", "m1", "m8", "x9"],
        },
        {
            "name": "Kitchen basics",
            "description": "Skills that last.",
            "reason": "It fits the niche.",
            "evidence": ["p1"],
        },
        {"name": "Invented", "description": "x", "reason": "x", "evidence": ["d99"]},
    ],
    "formats": [
        {
            "platform": "youtube",
            "format": "short",
            "reason": "It suits quick recipes.",
            "evidence": ["p1"],
        }
    ],
    "trending_topics": [
        {"topic": "One-pot meals", "relevance": "They save time.", "evidence": ["t1"]},
        {"topic": "Air fryers", "relevance": "Everybody has one.", "evidence": ["p1"]},
    ],
    "competitor_patterns": [
        {
            "pattern": "They show no mistakes.",
            "opportunity": "Show how to rescue a dish.",
            "evidence": ["t2"],
        },
        {"pattern": "They are loud.", "opportunity": "Be calm.", "evidence": ["t1"]},
    ],
    "posting_frequency": [
        {
            "platform": "youtube",
            "posts_per_week": 3,
            "reason": "This can be kept up.",
            "evidence": ["p1"],
        }
    ],
    "platform_recommendations": [
        {
            "platform": "youtube",
            "action": "Make a series of 3 parts.",
            "reason": "Viewers can come back.",
            "evidence": ["p1"],
        }
    ],
    "growth_opportunities": [
        {
            "horizon": "short_term",
            "action": "Answer questions from comments.",
            "reason": "It shows what is unclear.",
            "evidence": ["p2"],
        },
        {
            "horizon": "long_term",
            "action": "Build a library of basics.",
            "reason": "Basics stay useful.",
            "evidence": ["p1"],
        },
    ],
}

TOPICS = (
    "Lentil soup without soaking",
    "Rescuing burnt rice",
    "Freezer friendly curries",
    "Knife skills with onions",
    "Leftover roti snacks",
    "Pressure cooker safety",
    "Lunchbox ideas children finish",
)


def entry(day: int, **values: Any) -> dict[str, Any]:
    defaults = {
        "day": day,
        "platform": "youtube",
        "topic": TOPICS[(day - 1) % 7],
        "pillar": "Quick dinners",
        "format": "short",
        "target_audience": "Working parents",
        "hook": f"Dinner is late again? {TOPICS[(day - 1) % 7]}.",
        "objective": "Get viewers to save it.",
        "reason": "It fits their short evenings.",
        "evidence": ["p2", "t1"],
    }
    return defaults | values


CALENDAR = {"entries": [entry(day) for day in range(1, 8)]}

