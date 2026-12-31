"""Keeps only those suggestions of a model that rest on something that really exists.

The rules for texts are those of app/analytics/evidence.py: the model writes no numbers
but small ones in advice, no titles, and no links. In addition, claims about trends need
research, claims about results need the creator's own numbers, and nobody but
app/strategy/calendar.py says when to post.

The rules that look for words know only English ones. Whether the evidence proves a
suggestion, only a person can tell.
"""

import re
from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any, TypeVar

from pydantic import BaseModel

from app.analytics.evidence import MIN_TITLE_WORDS, NUMBER, ClaimFilter, normal
from app.models.enums import ContentType, Platform
from app.schemas.strategy import (
    Basis,
    CalendarDraft,
    CalendarEntry,
    CompetitorPattern,
    FormatAdvice,
    Frequency,
    Opportunity,
    Pillar,
    PlatformAdvice,
    PostingWindow,
    StrategyDraft,
    Supported,
    SupportedStatement,
    TrendingTopic,
)
from app.strategy.calendar import is_repeated, weekday
from app.strategy.inputs import COMPETITOR_PATTERN, TREND, Inputs

MAX_ITEMS = 6
MAX_PILLARS = 5
MAX_POSTS_PER_WEEK = 21

FORMATS = {
    Platform.YOUTUBE: {ContentType.VIDEO, ContentType.SHORT},
    Platform.INSTAGRAM: {
        ContentType.REEL,
        ContentType.POST,
        ContentType.CAROUSEL,
        ContentType.STORY,
    },
}

# These say what to do, so they may have small numbers. All others say what is.
ADVICE = {"name", "topic", "action", "opportunity", "target_audience", "hook", "objective"}
# What must not be about a topic to avoid. Elsewhere, it may be named to advise against it.
SUBJECTS = {"name", "topic", "hook"}

# A number of these is a result, however small it is.
RESULT_NUMBER = re.compile(
    r"(\d+(?:[.,\s]\d+)*)\s*(?:k|m|thousand|million)?\s+(?:\w+\s+)?"
    r"(?:views?|likes?|comments?|shares|saves|subscribers?|followers?|impressions?"
    r"|reach|clicks?)\b",
    re.IGNORECASE,
)
_DAYTIME = r"(?:morning|noon|midday|afternoon|evening|night|midnight|lunchtime)s?"
POSTING_TIME = re.compile(
    r"\b(?:at|around|by|before|after|from|until|between)\s+\d{1,2}:\d{2}\b"
    r"|\bbest (?:time|hour|moment)s?\b"
    r"|\b(?:post|publish|upload|schedul|releas|go(?:es)? live"
    r"|share (?:it|them|this|posts?|videos?|reels?|shorts?)\b)\w*\b[^.!?\n]{0,60}?"
    r"(?:\b\d{1,2}:\d{2}\b|\b\d{1,2}\s*(?:[ap]\.?m\b|h\b|o'clock)"
    r"|\b(?:in|at|during|before|after|around|every|each|by|early|late|\w+day)\s+"
    rf"(?:the\s+)?(?:early\s+|late\s+)?{_DAYTIME}\b)",
    re.IGNORECASE,
)
# What must be shown by evidence of a certain kind.
CLAIMS = {
    Basis.PUBLIC_RESEARCH: re.compile(
        r"\b(?:trending|going viral|viral right now|on the rise"
        r"|(?:current|growing|new|latest|viral|hot|big|recent) (?:trends?|topics?)"
        r"|(?:currently|now|very|increasingly|extremely) popular"
        r"|popular (?:right now|at the moment|these days)"
        r"|every(?:one|body) is (?:talking|making|doing|watching)"
        r"|competitors? (?:are|is|do|does|post|use|cover)\w*)\b",
        re.IGNORECASE,
    ),
    Basis.OWN_DATA: re.compile(
        r"\b(?:(?:best|top|worst|better|well)[- ]perform\w+|outperform\w*"
        r"|perform(?:s|ed)? (?:best|better|well|worse|worst|poorly)"
        r"|your (?:most (?:successful|popular|watched|viewed)|best|top|strongest|weakest)"
        r" (?:videos?|posts?|reels?|shorts?|content|topics?|formats?)"
        r"|your (?:analytics|data|numbers|metrics) (?:show|suggest|indicate|prove)\w*)\b",
        re.IGNORECASE,
    ),
}

T = TypeVar("T", bound=Supported)


class StrategyFilter(ClaimFilter):
    """Use one for each strategy. Counts what it leaves out."""

    def __init__(self, inputs: Inputs, request: str) -> None:
        super().__init__(inputs.points, request)
        self._inputs = inputs
        stated = " ".join([request, *(str(value) for _, value in inputs.facts.values())])
        self._stated = set(NUMBER.findall(stated))
        self._known |= self._stated
        for finding in inputs.findings.values():
            self._known |= set(NUMBER.findall(finding.text))
        # A memory can be deleted, so its text must not stay in a report.
        self._titles |= {
            normal(text.partition(": ")[2])
            for _, text in inputs.memories.values()
            if len(text.split()) > MIN_TITLE_WORDS
        }
        self._avoid = [
            re.compile(rf"\b{re.escape(topic)}\b", re.IGNORECASE)
            for topic in inputs.topics_to_avoid
        ]
        self._times = 0
        self._claims = 0
        self._avoided = 0
        self._unfit = 0
        self._repeated = 0

    def strategy(self, draft: StrategyDraft) -> dict[str, Any]:
        """Return the fields of StrategyResult that come from the first answer."""
        frequencies: dict[Platform, Frequency] = {}
        for item in self._keep(draft.posting_frequency, Frequency):
            if 1 <= item.posts_per_week <= MAX_POSTS_PER_WEEK:
                frequencies.setdefault(item.platform, item)
            else:
                self._unfit += 1
        pillars: dict[str, Pillar] = {}
        for item in self._keep(draft.pillars, Pillar):
            pillars.setdefault(normal(item.name), item)
        formats: dict[tuple[Platform, ContentType], FormatAdvice] = {}
        for item in self._keep(draft.formats, FormatAdvice):
            formats.setdefault((item.platform, item.format), item)
        return {
            "summary": self._keep(draft.summary, SupportedStatement)[:MAX_ITEMS],
            "audience": self._keep(draft.audience, SupportedStatement)[:MAX_ITEMS],
            "pillars": list(pillars.values())[:MAX_PILLARS],
            "formats": list(formats.values())[:MAX_ITEMS],
            "trending_topics": self._keep(
                draft.trending_topics, TrendingTopic, finding=TREND
            )[:MAX_ITEMS],
            "competitor_patterns": self._keep(
                draft.competitor_patterns, CompetitorPattern, finding=COMPETITOR_PATTERN
            )[:MAX_ITEMS],
            "posting_frequency": list(frequencies.values()),
            "platform_recommendations": self._keep(
                draft.platform_recommendations, PlatformAdvice
            )[:MAX_ITEMS],
            "growth_opportunities": self._keep(draft.growth_opportunities, Opportunity)[
                :MAX_ITEMS
            ],
        }

    def calendar(
        self,
        draft: CalendarDraft,
        days: Sequence[date],
        pillars: Sequence[Pillar],
        windows: dict[Platform, PostingWindow],
    ) -> list[CalendarEntry]:
        """Return at most one entry for each day and platform, without repetitions."""
        names = {normal(pillar.name): pillar.name for pillar in pillars}
        kept: dict[tuple[date, Platform], CalendarEntry] = {}
        for item in sorted(draft.entries, key=lambda item: item.day):
            pillar = names.get(normal(item.pillar))
            if not 1 <= item.day <= len(days) or pillar is None:
                self._unfit += 1
                continue
            day = days[item.day - 1]
            entry = self._check(
                item,
                CalendarEntry,
                leave_out=frozenset({"day"}),
                pillar=pillar,
                date=day,
                weekday=weekday(day),
                posting_time=windows.get(item.platform),
            )
            if entry is None:
                continue
            others = list(kept.values())
            if is_repeated(entry.topic, [other.topic for other in others]) or normal(
                entry.hook
            ) in {normal(other.hook) for other in others}:
                self._repeated += 1
            elif (day, entry.platform) in kept:
                self._unfit += 1
            else:
                kept[day, entry.platform] = entry
        return list(kept.values())

    @property
    def limitations(self) -> list[str]:
        counts = {
            "they name a time to post, which only your own data may show": self._times,
            "they claim a trend or a result without evidence of it": self._claims,
            "they are about topics that you avoid": self._avoided,
            "they do not fit the platform, the pillars, or the week": self._unfit,
            "they repeat another topic of the calendar": self._repeated,
        }
        return super().limitations + [
            f"Suggestions left out because {reason}: {count}."
            for reason, count in counts.items()
            if count
        ]

    def _keep(
        self, drafts: Iterable[BaseModel], kind: type[T], *, finding: str | None = None
    ) -> list[T]:
        checked = (self._check(draft, kind, finding=finding) for draft in drafts)
        return [item for item in checked if item is not None]

    def _check(
        self,
        draft: Any,
        kind: type[T],
        *,
        finding: str | None = None,
        leave_out: frozenset[str] = frozenset(),
        **values: Any,
    ) -> T | None:
        """Return the draft with its checked evidence, or None if it cannot be used."""
        fields = draft.model_dump(exclude={"evidence", *leave_out}) | values
        platform: Platform | None = fields.get("platform")
        if platform is not None and not self._fits(platform, fields.get("format")):
            self._unfit += 1
            return None
        support = self._support(draft.evidence, platform, finding)
        if support is None:
            return None
        texts = {
            name: getattr(draft, name)
            for name, value in fields.items()
            # Not the names of platforms and formats, nor what we added.
            if type(value) is str and name not in values
        }
        if any(
            pattern.search(text)
            for pattern in self._avoid
            for name, text in texts.items()
            if name in SUBJECTS
        ):
            self._avoided += 1
            return None
        whole = "\n".join(texts.values())
        if POSTING_TIME.search(whole):
            self._times += 1
            return None
        if any(
            basis not in support["basis"] and pattern.search(whole)
            for basis, pattern in CLAIMS.items()
        ):
            self._claims += 1
            return None
        if not all(
            self._is_clean(text, is_advice=name in ADVICE) for name, text in texts.items()
        ):
            return None
        return kind(**fields, **support)

    def _fits(self, platform: Platform, format: ContentType | None) -> bool:
        active = self._inputs.platforms
        return (not active or platform in active) and (
            format is None or format in FORMATS[platform]
        )

    def _support(
        self, labels: Iterable[str], platform: Platform | None, finding: str | None
    ) -> dict[str, Any] | None:
        """Return the fields of Supported, from the labels that exist and may be used."""
        inputs = self._inputs
        labels = list(dict.fromkeys(labels))
        facts = [label for label in labels if label in inputs.facts]
        # An item that is about one kind of finding cannot rest on another kind.
        findings = [
            label
            for label in labels
            if label in inputs.findings
            and finding in (None, inputs.findings[label].kind)
        ]
        # Platforms define their numbers differently, so those of another say nothing.
        points = [
            label
            for label in labels
            if label in inputs.points
            and platform in (None, inputs.points[label].platform)
        ]
        memory_ids = [inputs.memories[i][0] for i in labels if i in inputs.memories]
        if not (facts or findings or points or memory_ids) or (finding and not findings):
            self._unsupported += 1
            return None
        if len({inputs.points[label].account_id for label in points}) > 1:
            self._mixed += 1
            return None
        found = {
            Basis.OWN_DATA: points,
            Basis.PUBLIC_RESEARCH: findings,
            Basis.PROFILE: facts,
            Basis.MEMORY: memory_ids,
        }
        return {
            "evidence": [*facts, *findings, *points],
            "memory_ids": memory_ids,
            "basis": [basis for basis, items in found.items() if items],
        }

    def _has_figures(self, text: str, *, is_advice: bool = False) -> bool:
        text = re.sub(r"\b[pt]\d+\b", "", text)  # Labels, as in the other filter.
        return super()._has_figures(text, is_advice=is_advice) or any(
            number not in self._stated for number in RESULT_NUMBER.findall(text)
        )
