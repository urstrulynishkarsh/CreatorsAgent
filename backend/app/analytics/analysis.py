"""Everything that is calculated from the platforms' numbers. No model is involved.

- A missing value stays missing. It is never taken for zero, and a group counts only
  the content that has the value.
- Without a denominator, or with zero, there is no rate and no percentage.
- Every account is analyzed by itself. The platforms define metrics of the same name
  differently, so nothing here ever compares two of them.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from uuid import UUID

from app.analytics.schemas import (
    ContentPerformance,
    DataPoint,
    Metrics,
    Performance,
    Period,
)
from app.models.enums import Platform

# When YouTube changed what a view is: Shorts count from the first frame (2025), then
# all videos do (announced on this day in 2026), and people who watch together count
# separately, also in the watch time. Values before and after must not be compared.
# engagedViews has kept its meaning.
# https://developers.google.com/youtube/analytics/revision_history
VIEW_CHANGES = (date(2025, 4, 30), date(2026, 8, 27), date(2026, 11, 16))
CHANGED_METRICS = {"views", "minutes_watched"}

TITLES = {Platform.YOUTUBE: "YouTube", Platform.INSTAGRAM: "Instagram"}

RANKED = 5
# Content needs some time before low numbers say anything.
MIN_AGE_DAYS = 7
# With fewer, an average or a ranking says little.
SMALL_SAMPLE = 5
WEEK = 7
# Longer periods are divided into four weeks each.
MAX_WEEKS = 30


@dataclass(frozen=True)
class Rules:
    """How a platform's numbers are used."""

    # What content is ranked by.
    basis: str
    # The engagement rate is 100 * the sum of `engagements` / `audience`.
    engagements: tuple[str, ...]
    audience: str


RULES = {
    Platform.YOUTUBE: Rules(
        basis="engaged_views",
        engagements=("likes", "comments", "shares"),
        audience="engaged_views",
    ),
    Platform.INSTAGRAM: Rules(
        basis="reach",
        engagements=("likes", "comments", "shares", "saves"),
        audience="reach",
    ),
}

# What the platforms' own values mean, in our words.
METRICS = {
    Platform.YOUTUBE: {
        "views": "Views as YouTube counts them. The definition changed on 2025-04-30"
        " (Shorts) and in 2026 (all videos).",
        "engaged_views": "Views that went past the first frame, or began with a click.",
        "minutes_watched": "Estimated minutes watched. Since 2026-11-16, people who watch"
        " together count separately.",
        "average_view_seconds": "Average length of a playback, in seconds.",
        "average_view_percentage": "Average part of a video that a playback covered.",
        "likes": "Likes given.",
        "comments": "Comments written.",
        "shares": "Uses of the Share button.",
        "subscribers_gained": "New subscribers. For a video, only those from its page.",
        "subscribers_lost": "Lost subscribers. For a video, only those from its page.",
    },
    Platform.INSTAGRAM: {
        "reach": "Accounts that saw it, as estimated by Instagram.",
        "views": "Views as Instagram counts them, which is not how YouTube does.",
        "likes": "Likes.",
        "comments": "Comments.",
        "shares": "Shares.",
        "saves": "How often it was saved.",
        "interactions": "All interactions, as counted by Instagram.",
    },
}

# What we calculate. NAME stands for the name of a metric.
CALCULATIONS = {
    Platform.YOUTUBE: {
        "engagement_rate": "100 * (likes + comments + shares) / engaged views.",
    },
    Platform.INSTAGRAM: {
        "engagement_rate": "100 * (likes + comments + shares + saves) / reach.",
    },
}
COMMON_CALCULATIONS = {
    "NAME_change": "The value of the period minus the one of the period before.",
    "NAME_change_percent": "The same as a percentage of the period before.",
    "NAME_gained": "What was added since the last stored measurement.",
    "days_since_measurement": "How long ago the last stored measurement was made.",
    "content_count": "The number of videos or posts in the group.",
    "total_NAME": "The sum over the content that has the value.",
    "average_NAME": "That sum divided by the number of videos or posts that have it.",
    "part_NUMBER": "The sum of the daily values of a part of the time, oldest first.",
}


@dataclass(frozen=True)
class Earlier:
    """A measurement of the same content that was stored before."""

    metrics: Metrics
    days_ago: float


class Analysis:
    """The data points of all accounts, and what is missing from them."""

    def __init__(self) -> None:
        self.points: dict[str, DataPoint] = {}
        self.limitations: list[str] = []

    def add_account(
        self,
        account_id: UUID,
        performance: Performance,
        earlier: dict[str, Earlier],
        *,
        calculate: bool,
    ) -> None:
        """With `calculate=False`, only the platform's values and their order are used."""
        _Account(self, account_id, performance, earlier, calculate).add()

    def add_topics(self, topics: dict[str, list[str]]) -> None:
        """Group content by topics: by name, the labels of the content.

        Content of several accounts becomes several groups.
        """
        for name, labels in topics.items():
            groups: dict[UUID, list[str]] = defaultdict(list)
            for label in dict.fromkeys(labels):
                point = self.points.get(label)
                if point is not None and point.kind == "content":
                    groups[point.account_id].append(label)
            for members in groups.values():
                self.add_group("topic", name, members)

    def add_group(self, kind: str, name: str, labels: list[str]) -> str:
        points = [self.points[label] for label in labels]
        first = points[0]
        return self.add(
            DataPoint(
                platform=first.platform,
                account_id=first.account_id,
                kind=kind,
                name=name,
                period=first.period,
                calculated=summarize(
                    [point.raw for point in points], RULES[first.platform]
                ),
                based_on=labels,
                raw_is_total=first.raw_is_total,
                retrieved_at=first.retrieved_at,
            )
        )

    def add(self, point: DataPoint) -> str:
        label = f"d{len(self.points) + 1}"
        self.points[label] = point
        return label


class _Account:
    def __init__(
        self,
        analysis: Analysis,
        account_id: UUID,
        performance: Performance,
        earlier: dict[str, Earlier],
        calculate: bool,
    ) -> None:
        self._analysis = analysis
        self._account_id = account_id
        self._data = performance
        self._earlier = earlier
        self._calculate = calculate
        self._rules = RULES[performance.platform]
        # Whether content has values of its own for each period.
        self._has_periods = any(item.current for item in performance.content) or bool(
            performance.by_day
        )
        self._content: dict[str, ContentPerformance] = {}

    def add(self) -> None:
        data = self._data
        self._analysis.limitations += data.limitations
        self._add_totals()
        for item in data.content:
            self._add_content(item)
        if self._calculate:
            self._add_weeks()
            self._add_formats()
            if not self._has_periods:
                self._add_publication_periods()
        self._add_rankings()
        if data.content and len(data.content) < SMALL_SAMPLE:
            self._limit(
                f"There are only {len(data.content)} videos or posts to compare, which"
                " is too few for reliable patterns."
            )
        if not data.content:
            self._limit("There are no videos or posts in this time.")

    def _add_totals(self) -> None:
        data = self._data
        labels = [
            self._point("account", period=period, raw=values)
            for period, values in (
                (data.period, data.current),
                (data.previous_period, data.previous),
            )
            if values
        ]
        if len(labels) < 2 or not self._calculate:
            return
        days, days_before = (
            sum(period.contains(day) for day in data.by_day)
            for period in (data.period, data.previous_period)
        )
        if days != days_before:
            self._limit(
                f"There is data for {days} days of the period, and for {days_before} days"
                " of the one before, so they are not fully comparable."
            )
        self._point(
            "comparison",
            period=data.period,
            calculated=compare(data.current, data.previous, self._not_comparable()),
            based_on=labels,
        )

    def _add_content(self, item: ContentPerformance) -> None:
        raw = item.current if self._has_periods else item.total
        calculated: Metrics = {}
        if self._calculate:
            rate = engagement_rate(raw, self._rules)
            if rate is not None:
                calculated["engagement_rate"] = rate
            if self._has_periods and self._existed_before(item):
                calculated |= compare(raw, item.previous, self._not_comparable())
            earlier = self._earlier.get(item.platform_content_id)
            if not self._has_periods and earlier:
                calculated |= _gained(raw, earlier)
        label = self._point(
            "content",
            name=item.title,
            period=self._data.period if self._has_periods else None,
            raw=raw,
            raw_before=item.previous,
            calculated=calculated,
            content_type=item.content_type,
            published_at=item.published_at,
            url=item.url,
            raw_is_total=not self._has_periods,
        )
        self._content[label] = item

    def _add_weeks(self) -> None:
        """Sum up the days, for the development over both periods."""
        data = self._data
        if not data.by_day:
            return
        whole = Period(start=data.previous_period.start, end=data.period.end)
        length = WEEK if whole.days <= MAX_WEEKS * WEEK else 4 * WEEK
        sums: Metrics = {}
        for number, week in enumerate(split(whole, length), start=1):
            days = [values for day, values in data.by_day.items() if week.contains(day)]
            total = _sum(days, self._rules.basis)
            if total is not None:
                sums[f"part_{number}"] = total
        if len(sums) > 1:
            name = f"{self._rules.basis} in parts of {length} days, oldest first"
            self._point("weeks", name=name, period=whole, calculated=sums)

    def _add_formats(self) -> None:
        groups: dict[str, list[str]] = defaultdict(list)
        for label, item in self._content.items():
            if item.content_type is not None:
                groups[item.content_type.value].append(label)
        if len(groups) > 1:
            for name, labels in groups.items():
                self._analysis.add_group("format", name, labels)

    def _add_publication_periods(self) -> None:
        """For platforms without values by period, compare what was published in them."""
        data = self._data
        for name, period in (
            ("published in the period", data.period),
            ("published in the period before", data.previous_period),
        ):
            labels = [
                label
                for label, item in self._content.items()
                if period.contains(item.published_at.date())
            ]
            if labels:
                self._analysis.add_group("account", name, labels)

    def _add_rankings(self) -> None:
        basis = self._rules.basis
        end = self._data.period.end
        old_enough = {
            label: values[basis]
            for label, item in self._content.items()
            if basis in (values := self._analysis.points[label].raw)
            and (end - item.published_at.date()).days >= MIN_AGE_DAYS
        }
        if len(old_enough) < 2:
            return
        order = sorted(old_enough, key=lambda label: old_enough[label], reverse=True)
        # Nothing is in both lists.
        half = min(RANKED, len(order) // 2)
        self._point("ranking", name=f"highest {basis}", based_on=order[:half])
        self._point("ranking", name=f"lowest {basis}", based_on=order[::-1][:half])

        losses = {
            label: before - now
            for label, item in self._content.items()
            if self._existed_before(item)
            and (before := item.previous.get(basis)) is not None
            and (now := item.current.get(basis)) is not None
            and now < before
        }
        declining = sorted(losses, key=lambda label: losses[label], reverse=True)
        if declining:
            self._point(
                "ranking", name=f"declining {basis}", based_on=declining[:RANKED]
            )

    def _existed_before(self, item: ContentPerformance) -> bool:
        """Whether the item was public during the whole period before."""
        return item.published_at.date() < self._data.previous_period.start

    def _not_comparable(self) -> set[str]:
        """Return the metrics whose meaning changed within the two periods."""
        data = self._data
        first, last = data.previous_period.start, data.period.end
        if data.platform != Platform.YOUTUBE or not any(
            first < day <= last for day in VIEW_CHANGES
        ):
            return set()
        self._limit(
            "YouTube changed what it counts as a view during this time. So views and"
            " minutes watched are not compared, and engaged views are used instead."
        )
        return CHANGED_METRICS

    def _limit(self, text: str) -> None:
        if text.startswith("There"):  # Otherwise the text names the platform.
            text = f"{TITLES[self._data.platform]}: {text}"
        if text not in self._analysis.limitations:
            self._analysis.limitations.append(text)

    def _point(self, kind: str, **values: object) -> str:
        return self._analysis.add(
            DataPoint(
                platform=self._data.platform,
                account_id=self._account_id,
                kind=kind,
                retrieved_at=self._data.retrieved_at,
                **values,
            )
        )


def engagement_rate(metrics: Metrics, rules: Rules) -> float | None:
    """Return a percentage, or None if a part of it is missing or the audience is 0."""
    names = (*rules.engagements, rules.audience)
    if any(name not in metrics for name in names) or not metrics[rules.audience]:
        return None
    engagements = sum(metrics[name] for name in rules.engagements)
    return _round(100 * engagements / metrics[rules.audience])


def compare(current: Metrics, previous: Metrics, leave_out: Iterable[str] = ()) -> Metrics:
    """Return the changes of what both have. From zero, there is no percentage."""
    changes: Metrics = {}
    for name in current:
        if name not in previous or name in leave_out:
            continue
        change = current[name] - previous[name]
        changes[f"{name}_change"] = _round(change)
        if previous[name]:
            changes[f"{name}_change_percent"] = _round(100 * change / previous[name])
    return changes


def summarize(items: Sequence[Metrics], rules: Rules) -> Metrics:
    """Return totals and averages of a group, and its engagement rate.

    The rate is that of the whole group, so that content that few people saw does not
    weigh as much as content that many saw.
    """
    result: Metrics = {"content_count": len(items)}
    names = dict.fromkeys(name for item in items for name in item)
    for name in names:
        values = [item[name] for item in items if name in item]
        # The sum of averages means nothing, and their average ignores the audience.
        if not name.startswith("average_"):
            result[f"total_{name}"] = _round(sum(values))
            result[f"average_{name}"] = _round(sum(values) / len(values))
    parts = (*rules.engagements, rules.audience)
    whole = [item for item in items if all(name in item for name in parts)]
    sums = {name: sum(item[name] for item in whole) for name in parts}
    rate = engagement_rate(sums, rules)
    if rate is not None:
        result["engagement_rate"] = rate
    return result


def split(period: Period, days: int) -> list[Period]:
    """Divide the end of a period into equal parts. What is left at its start is not
    included, because a shorter part would look like a low one."""
    parts = []
    end = period.end
    while (end - period.start).days + 1 >= days:
        parts.append(Period(start=end - timedelta(days=days - 1), end=end))
        end -= timedelta(days=days)
    return parts[::-1]


def _gained(current: Metrics, earlier: Earlier) -> Metrics:
    gained: Metrics = {
        f"{name}_gained": _round(value - earlier.metrics[name])
        for name, value in current.items()
        if name in earlier.metrics
    }
    if gained:
        gained["days_since_measurement"] = _round(earlier.days_ago)
    return gained


def _sum(items: Iterable[Metrics], name: str) -> int | float | None:
    values = [item[name] for item in items if name in item]
    return _round(sum(values)) if values else None


def _round(value: int | float) -> int | float:
    return round(value, 2) if isinstance(value, float) else value
