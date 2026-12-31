"""Keeps only those texts of a model that cannot pass off invented numbers as real.

The model writes no numbers at all: it names the data, and the creator sees the data
itself. This also keeps the platforms' numbers and titles in one place, where they can
be deleted. Numbers written as words ("twice as many") are not recognized, and whether
the data proves a text, only a person can tell.
"""

import re
from collections.abc import Iterable
from uuid import UUID

from app.analytics.schemas import DataPoint
from app.schemas.analytics import (
    PerformanceAnalysis,
    Recommendation,
    RecommendationDraft,
    Statement,
    TopicPlan,
)

MAX_ITEMS = 6
MAX_TOPICS = 8
# A topic with a single video is no topic.
MIN_TOPIC_SIZE = 2
MAX_NAME_LENGTH = 100
# Shorter titles can be ordinary words.
MIN_TITLE_WORDS = 4
# Advice may have small numbers, such as "2 posts a week" or "the first 5 seconds".
MAX_ADVICE_NUMBER = 60

LINK = re.compile(r"https?://|www\.", re.IGNORECASE)
NUMBER = re.compile(r"\d+(?:[.,\s]\d+)*")
# Always about a result, so not even advice may have them.
RATIO = re.compile(r"\d\s*(?:%|percent\b|x\b|×|times\b)", re.IGNORECASE)


class ClaimFilter:
    """Use one for each analysis. Counts what it leaves out."""

    def __init__(self, points: dict[str, DataPoint], request: str) -> None:
        self._points = points
        names = [point.name for point in points.values() if point.name]
        # A number in a title can be a part of its topic, such as "GPT-5".
        self._known = {
            number for text in (*names, request) for number in NUMBER.findall(text)
        }
        self._titles = {
            _normal(point.name)
            for point in points.values()
            if point.kind == "content"
            and point.name
            and len(point.name.split()) >= MIN_TITLE_WORDS
        }
        self._unsupported = 0
        self._mixed = 0
        self._figures = 0

    def topics(self, plan: TopicPlan) -> dict[str, list[str]]:
        """Return the content of each topic, by its name."""
        topics: dict[str, list[str]] = {}
        for draft in plan.topics:
            name = " ".join(draft.name.split())
            labels = [
                label
                for label in dict.fromkeys(draft.content)
                if label in self._points and self._points[label].kind == "content"
            ]
            if (
                name
                and len(name) <= MAX_NAME_LENGTH
                and len(labels) >= MIN_TOPIC_SIZE
                and not self._has_figures(name)
            ):
                topics.setdefault(name, labels)
        return dict(list(topics.items())[:MAX_TOPICS])

    def statements(self, items: Iterable[Statement]) -> list[Statement]:
        kept = []
        for item in items:
            evidence = self._evidence(item)
            if evidence and self._is_clean(item.text):
                kept.append(Statement(text=item.text, evidence=evidence))
        return kept[:MAX_ITEMS]

    def recommendations(
        self, analysis: PerformanceAnalysis, memory_ids: dict[str, UUID]
    ) -> list[Recommendation]:
        kept = []
        for item in analysis.recommendations:
            evidence = self._evidence(item)
            if (
                evidence
                and self._is_clean(item.reason)
                and self._is_clean(item.action, is_advice=True)
            ):
                kept.append(
                    Recommendation(
                        action=item.action,
                        reason=item.reason,
                        evidence=evidence,
                        memory_ids=[
                            memory_ids[label]
                            for label in dict.fromkeys(item.memories)
                            if label in memory_ids
                        ],
                    )
                )
        return kept[:MAX_ITEMS]

    def questions(self, texts: Iterable[str]) -> list[str]:
        return [text for text in texts if text.strip() and self._is_clean(text)][
            :MAX_ITEMS
        ]

    @property
    def limitations(self) -> list[str]:
        found = []
        if self._unsupported:
            found.append(
                f"Statements left out because no data supports them: {self._unsupported}."
            )
        if self._mixed:
            found.append(
                "Statements left out because they compare different accounts, whose"
                f" numbers are defined differently: {self._mixed}."
            )
        if self._figures:
            found.append(
                "Statements left out because the model wrote numbers, titles, or links"
                f" itself: {self._figures}."
            )
        return found

    def _evidence(self, item: Statement | RecommendationDraft) -> list[str]:
        """Return the labels that exist, or nothing if the item cannot be used."""
        labels = [i for i in dict.fromkeys(item.evidence) if i in self._points]
        if not labels:
            self._unsupported += 1
        elif len({self._points[label].account_id for label in labels}) > 1:
            self._mixed += 1
            return []
        return labels

    def _is_clean(self, text: str, *, is_advice: bool = False) -> bool:
        normal = _normal(text)
        is_clean = (
            bool(normal)
            and LINK.search(text) is None
            and not any(title in normal for title in self._titles)
            and not self._has_figures(text, is_advice=is_advice)
        )
        self._figures += not is_clean
        return is_clean

    def _has_figures(self, text: str, *, is_advice: bool = False) -> bool:
        if RATIO.search(text):
            return True
        # Labels are references and not numbers.
        text = re.sub(r"\b[dm]\d+\b", "", text)
        return any(
            number not in self._known
            and not (
                is_advice
                and number.isdecimal()
                and len(number) < 4
                and int(number) <= MAX_ADVICE_NUMBER
            )
            for number in NUMBER.findall(text)
        )


def _normal(text: str) -> str:
    return " ".join(text.casefold().split())
