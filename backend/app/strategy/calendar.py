"""The parts of a content calendar that no model decides: days, times, and repetition."""

import re
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from statistics import median
from uuid import UUID
from zoneinfo import ZoneInfo

from app.analytics.analysis import MIN_AGE_DAYS, RULES, SMALL_SAMPLE
from app.analytics.schemas import DataPoint
from app.models.enums import Platform
from app.schemas.strategy import PostingWindow

DAYS = 7
WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)

WINDOW_HOURS = 3
# Our own choice, so that small random differences do not become advice. It is no test of
# significance.
MIN_ADVANTAGE = 1.2

# Topics that share at least this part of their words are the same.
MAX_SIMILARITY = 0.5
COMMON_WORDS = frozenset(
    "about and are for from how into our that the this what when why with you your".split()
)


def calendar_days(timezone: str) -> list[date]:
    """The seven days from tomorrow, where the creator lives."""
    today = datetime.now(UTC).astimezone(ZoneInfo(timezone)).date()
    return [today + timedelta(days=n) for n in range(1, DAYS + 1)]


def weekday(day: date) -> str:
    """Not strftime, whose answer depends on the machine's language."""
    return WEEKDAYS[day.weekday()]


def is_repeated(topic: str, earlier: list[str]) -> bool:
    words = _words(topic)
    return any(
        len(words & other) / len(words | other) >= MAX_SIMILARITY
        for other in map(_words, earlier)
        if words | other
    )


def _words(text: str) -> set[str]:
    words = set(re.findall(r"\w+", text.casefold()))
    # A topic can consist of short or common words only.
    return {w for w in words if len(w) > 2 and w not in COMMON_WORDS} or words


def find_posting_windows(
    points: dict[str, DataPoint], timezone: str
) -> dict[Platform, PostingWindow]:
    """Return the time of day in which the creator's own posts clearly did best.

    There is none unless two times of day have enough posts to compare, which most
    creators do not have. This shows what happened, and not that the time was the reason.

    Leave out platforms whose data must not be calculated with.
    """
    accounts: dict[UUID, dict[str, DataPoint]] = defaultdict(dict)
    for label, point in points.items():
        if _is_comparable(point):
            accounts[point.account_id][label] = point
    windows: dict[Platform, PostingWindow] = {}
    # Accounts are never mixed. Of several on one platform, the one with the most counts.
    for posts in sorted(accounts.values(), key=len):
        platform = next(iter(posts.values())).platform
        windows.pop(platform, None)
        window = _best_window(platform, posts, timezone)
        if window is not None:
            windows[platform] = window
    return windows


def _is_comparable(point: DataPoint) -> bool:
    """Whether its value covers the whole time since the publication, and some days."""
    if (
        point.kind != "content"
        or point.published_at is None
        or RULES[point.platform].basis not in point.raw
    ):
        return False
    published = point.published_at.date()
    if point.raw_is_total:
        return (point.retrieved_at.date() - published).days >= MIN_AGE_DAYS
    return (
        point.period is not None
        and published >= point.period.start
        and (point.period.end - published).days >= MIN_AGE_DAYS
    )


def _best_window(
    platform: Platform, posts: dict[str, DataPoint], timezone: str
) -> PostingWindow | None:
    zone = ZoneInfo(timezone)
    groups: dict[int, list[str]] = defaultdict(list)
    for label, point in posts.items():
        groups[point.published_at.astimezone(zone).hour // WINDOW_HOURS].append(label)
    basis = RULES[platform].basis
    # The median, so that a single hit does not decide.
    results = {
        number: median(posts[label].raw[basis] for label in labels)
        for number, labels in groups.items()
        if len(labels) >= SMALL_SAMPLE
    }
    if len(results) < 2:
        return None
    best, second = sorted(results, key=lambda number: results[number], reverse=True)[:2]
    if not results[best] or results[best] < MIN_ADVANTAGE * results[second]:
        return None
    start = best * WINDOW_HOURS
    return PostingWindow(
        platform=platform,
        start=f"{start:02}:00",
        end=f"{(start + WINDOW_HOURS) % 24:02}:00",
        timezone=timezone,
        evidence=[label for number in sorted(results) for label in groups[number]],
    )
