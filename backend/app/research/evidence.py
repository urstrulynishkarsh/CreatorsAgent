"""Keeps only those findings of a model that name sources which were really found.

This cannot tell whether a source proves the finding: only a person can.
"""

import re
from collections.abc import Sequence
from typing import Any, TypeVar
from uuid import UUID

from pydantic import BaseModel

from app.research.schemas import Source
from app.schemas.research import TrendAnalysis, VideoIdea

MAX_ITEMS = 5
MAX_KEYWORDS = 15

# Shorter titles can be ordinary words, such as "AI tools".
MIN_TITLE_WORDS = 4
MIN_COUNT = 1000
YEARS = range(1900, 2101)

LINK = re.compile(r"https?://|www\.", re.IGNORECASE)
# 1234567 and 1,234,567, also with points or spaces.
NUMBER = re.compile(r"\d{1,3}(?:[,.\s]\d{3})+(?!\d)|\d+")

T = TypeVar("T", bound=BaseModel)


class EvidenceFilter:
    """Use one for each analysis. Counts what it leaves out."""

    def __init__(self, sources: dict[str, Source]) -> None:
        self._labels = set(sources)
        self._competitors = {k for k, v in sources.items() if v.is_competitor}
        self._titles = {
            _normal(source.title)
            for source in sources.values()
            if len(source.title.split()) >= MIN_TITLE_WORDS
        }
        self._counts = {
            str(count)
            for source in sources.values()
            for count in source.statistics.values()
            if count >= MIN_COUNT and count not in YEARS
        }
        self._unsupported = 0
        self._copied = 0

    def apply(
        self, analysis: TrendAnalysis, memory_ids: dict[str, UUID]
    ) -> dict[str, Any]:
        """Return the fields of TrendResearchResult that come from the model."""
        summary = self._keep([analysis.summary], self._labels)
        ideas = self._keep(analysis.ideas, self._labels)
        keywords = dict.fromkeys(word.strip() for word in analysis.suggested_keywords)
        return {
            "summary": summary[0] if summary else None,
            "trends": self._keep(analysis.trends, self._labels),
            "formats": self._keep(analysis.formats, self._labels),
            "competitor_patterns": self._keep(
                analysis.competitor_patterns, self._competitors
            ),
            "ideas": [
                VideoIdea(
                    **idea.model_dump(exclude={"memories"}),
                    memory_ids=[
                        memory_ids[label]
                        for label in dict.fromkeys(idea.memories)
                        if label in memory_ids
                    ],
                )
                for idea in ideas
            ],
            "audience_signals": self._keep(analysis.audience_signals, self._labels),
            "suggested_keywords": [
                word for word in keywords if word and not self._copies(word)
            ][:MAX_KEYWORDS],
        }

    @property
    def limitations(self) -> list[str]:
        found = []
        if self._unsupported:
            found.append(
                f"Findings left out because no source supports them: {self._unsupported}."
            )
        if self._copied:
            found.append(
                "Findings left out because they repeat a source's title or counts, or"
                f" contain a link: {self._copied}."
            )
        return found

    def _keep(self, findings: Sequence[T], allowed: set[str]) -> list[T]:
        kept = []
        for finding in findings:
            evidence = [i for i in dict.fromkeys(finding.evidence) if i in allowed]
            texts = finding.model_dump(exclude={"evidence", "memories"}).values()
            if not evidence:
                self._unsupported += 1
            elif self._copies("\n".join(texts)):
                self._copied += 1
            else:
                kept.append(finding.model_copy(update={"evidence": evidence}))
        return kept[:MAX_ITEMS]

    def _copies(self, text: str) -> bool:
        """Whether the text repeats what must be deletable, or has a link.

        Findings are kept for longer than YouTube's data may be. Links belong to the
        sources, because a model can invent them.
        """
        normal = _normal(text)
        numbers = {re.sub(r"\D", "", item) for item in NUMBER.findall(text)}
        return (
            LINK.search(text) is not None
            or any(title in normal for title in self._titles)
            or not numbers.isdisjoint(self._counts)
        )


def _normal(text: str) -> str:
    return " ".join(text.casefold().split())
