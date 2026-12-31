"""What the trend research agent asks a model for, and what it returns."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchPlan(_Strict):
    searches: list[str]


class Finding(_Strict):
    description: str
    # Labels of the sources that show it, such as "s3".
    evidence: list[str]


class Trend(Finding):
    topic: str


class ContentFormat(Finding):
    name: str


class _Idea(_Strict):
    title: str
    format: str
    angle: str
    gap: str
    evidence: list[str]


class IdeaDraft(_Idea):
    # Labels of the memories that it is based on, such as "m2".
    memories: list[str]


class VideoIdea(_Idea):
    memory_ids: list[UUID]


class TrendAnalysis(_Strict):
    """The answer of the model, before its evidence is checked."""

    summary: Finding
    trends: list[Trend]
    formats: list[ContentFormat]
    competitor_patterns: list[Finding]
    ideas: list[IdeaDraft]
    audience_signals: list[Finding]
    suggested_keywords: list[str]


class TrendResearchResult(_Strict):
    """The output of the agent, with or without memories.

    Evidence names sources of the report `report_id`. It is certain that they exist, but
    not that they prove the finding.
    """

    report_id: UUID
    # None if no source supports it.
    summary: Finding | None
    trends: list[Trend]
    formats: list[ContentFormat]
    competitor_patterns: list[Finding]
    ideas: list[VideoIdea]
    audience_signals: list[Finding]
    # Suggestions of the model. Unlike everything above, they have no evidence.
    suggested_keywords: list[str]
    # What is missing, and why.
    limitations: list[str]

    searches: list[str]
    period_days: int
    source_count: int
    memory_count: int
    competitors_not_found: list[str]
