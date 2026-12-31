"""Keeps only those texts of a model that rest on something that was heard or seen.

The model names the observations, and their times are taken from them, so it cannot make
up a time. It cannot make up a quote either, because those are looked up. Whether an
observation proves a text, only a person can tell.
"""

import re
from collections.abc import Iterable, Sequence

from app.analytics.evidence import LINK, normal
from app.schemas.video import (
    KeyMoment,
    Signal,
    VideoCategoryResult,
    VideoDraft,
    VideoStatement,
    VideoTopic,
)
from app.video.schemas import FrameObservation, TranscriptSegment

MAX_STATEMENTS = 8
MAX_TOPICS = 10
MAX_MOMENTS = 12
# Evidence that is further apart is not one moment.
MAX_MOMENT_SECONDS = 120

QUOTE = re.compile(r'["“«]([^"”»]+)["”»]')
# Shorter ones can be names or emphasis.
MIN_QUOTE_WORDS = 3
CLOCK = re.compile(r"\b\d{1,2}:\d{2}\b")


class VideoFilter:
    """Use one for each analysis. Counts what it leaves out."""

    def __init__(
        self,
        segments: Sequence[TranscriptSegment],
        frames: Sequence[FrameObservation],
    ) -> None:
        self._spans = {s.label: (s.start, s.end) for s in segments} | {
            f.label: (f.time, f.time) for f in frames
        }
        self._speech = {segment.label for segment in segments}
        # One text, because a quote can go beyond one segment.
        self._known = _words(
            " ".join(
                [
                    *(segment.text for segment in segments),
                    *(text for frame in frames for text in frame.visible_text),
                ]
            )
        )
        self._clocks = set(CLOCK.findall(self._known))
        self._unsupported = 0
        self._invented = 0
        self._scattered = 0

    def summary(self, draft: VideoDraft) -> list[VideoStatement]:
        return [
            VideoStatement(text=item.text, evidence=evidence, signals=self._signals(evidence))
            for item in draft.summary
            if (evidence := self._check(item.evidence, item.text))
        ][:MAX_STATEMENTS]

    def topics(self, draft: VideoDraft) -> list[VideoTopic]:
        topics: dict[str, VideoTopic] = {}
        for item in draft.topics:
            if evidence := self._check(item.evidence, item.name):
                topic = VideoTopic(
                    name=item.name, evidence=evidence, signals=self._signals(evidence)
                )
                topics.setdefault(normal(item.name), topic)
        return list(topics.values())[:MAX_TOPICS]

    def category(self, draft: VideoDraft) -> VideoCategoryResult | None:
        evidence = self._check(draft.category.evidence, draft.category.name.value)
        if not evidence:
            return None
        return VideoCategoryResult(
            name=draft.category.name, evidence=evidence, signals=self._signals(evidence)
        )

    def key_moments(self, draft: VideoDraft) -> list[KeyMoment]:
        moments = []
        for item in draft.key_moments:
            evidence = self._check(item.evidence, item.title, item.description)
            if not evidence:
                continue
            start = min(self._spans[label][0] for label in evidence)
            end = max(self._spans[label][1] for label in evidence)
            if end - start > MAX_MOMENT_SECONDS:
                self._scattered += 1
                continue
            moments.append(
                KeyMoment(
                    title=item.title,
                    description=item.description,
                    start=start,
                    end=end,
                    evidence=evidence,
                    signals=self._signals(evidence),
                )
            )
        # The first ones that the model named are the most important.
        return sorted(moments[:MAX_MOMENTS], key=lambda moment: moment.start)

    @property
    def limitations(self) -> list[str]:
        found = []
        if self._unsupported:
            found.append(
                "Statements left out because nothing that was heard or seen supports"
                f" them: {self._unsupported}."
            )
        if self._invented:
            found.append(
                "Statements left out because they have a quote or time that is not in the"
                f" video, or a link: {self._invented}."
            )
        if self._scattered:
            found.append(
                "Key moments left out because their evidence is too far apart:"
                f" {self._scattered}."
            )
        return found

    def _check(self, labels: Iterable[str], *texts: str) -> list[str]:
        """Return the labels that exist, or nothing if the texts cannot be used."""
        evidence = [i for i in dict.fromkeys(labels) if i in self._spans]
        if not evidence or not all(text.strip() for text in texts):
            self._unsupported += 1
            return []
        if any(self._is_invented(text) for text in texts):
            self._invented += 1
            return []
        return evidence

    def _is_invented(self, text: str) -> bool:
        return (
            LINK.search(text) is not None
            or not self._clocks.issuperset(CLOCK.findall(text))
            or any(
                len(words.split()) >= MIN_QUOTE_WORDS and words not in self._known
                for words in map(_words, QUOTE.findall(text))
            )
        )

    def _signals(self, evidence: Iterable[str]) -> list[Signal]:
        kinds = {
            Signal.SPEECH if label in self._speech else Signal.PICTURES
            for label in evidence
        }
        return [signal for signal in Signal if signal in kinds]


def _words(text: str) -> str:
    """Without punctuation, which models change in quotes. Keeps times such as 2:30."""
    return " ".join(re.findall(r"\d+:\d+|\w+", text.casefold().replace("’", "").replace("'", "")))
