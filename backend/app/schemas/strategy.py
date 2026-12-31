"""What the strategy agents ask a model for, what they return, and their endpoints."""

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import ContentType, Platform, ReportType
from app.schemas.creator_input import paragraph


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Basis(StrEnum):
    """What kind of evidence a suggestion has. Derived from its labels, not by a model."""

    # Numbers of the creator's own accounts.
    OWN_DATA = "own_data"
    # Findings of trend research, which a model wrote about public sources.
    PUBLIC_RESEARCH = "public_research"
    # What the creator wrote in their profile.
    PROFILE = "profile"
    MEMORY = "memory"


class Horizon(StrEnum):
    SHORT_TERM = "short_term"
    LONG_TERM = "long_term"


# The parts of a strategy, each once as the model writes it, and once after the check.


class _Statement(_Strict):
    text: str


class _Pillar(_Strict):
    name: str
    description: str
    reason: str


class _Format(_Strict):
    platform: Platform
    format: ContentType
    reason: str


class _TrendingTopic(_Strict):
    topic: str
    # Why it suits this creator.
    relevance: str


class _CompetitorPattern(_Strict):
    pattern: str
    opportunity: str


class _Frequency(_Strict):
    platform: Platform
    posts_per_week: int
    reason: str


class _PlatformAdvice(_Strict):
    platform: Platform
    action: str
    reason: str


class _Opportunity(_Strict):
    horizon: Horizon
    action: str
    reason: str


class _Entry(_Strict):
    platform: Platform
    topic: str
    pillar: str
    format: ContentType
    target_audience: str
    hook: str
    objective: str
    reason: str


class _Draft(_Strict):
    # Labels of what it is based on, such as "p1", "d7", "t3", or "m2".
    evidence: list[str]


class StatementDraft(_Statement, _Draft):
    pass


class PillarDraft(_Pillar, _Draft):
    pass


class FormatDraft(_Format, _Draft):
    pass


class TrendingTopicDraft(_TrendingTopic, _Draft):
    pass


class CompetitorPatternDraft(_CompetitorPattern, _Draft):
    pass


class FrequencyDraft(_Frequency, _Draft):
    pass


class PlatformAdviceDraft(_PlatformAdvice, _Draft):
    pass


class OpportunityDraft(_Opportunity, _Draft):
    pass


class EntryDraft(_Entry, _Draft):
    # 1 to 7. The application turns it into a date.
    day: int


class StrategyDraft(_Strict):
    """The first answer of the model, before it is checked."""

    summary: list[StatementDraft]
    audience: list[StatementDraft]
    pillars: list[PillarDraft]
    formats: list[FormatDraft]
    trending_topics: list[TrendingTopicDraft]
    competitor_patterns: list[CompetitorPatternDraft]
    posting_frequency: list[FrequencyDraft]
    platform_recommendations: list[PlatformAdviceDraft]
    growth_opportunities: list[OpportunityDraft]


class CalendarDraft(_Strict):
    """The second answer of the model, before it is checked."""

    entries: list[EntryDraft]


class Supported(_Strict):
    # Labels of the report's evidence. Memories are not among them.
    evidence: list[str]
    memory_ids: list[UUID]
    basis: list[Basis]


class SupportedStatement(_Statement, Supported):
    pass


class Pillar(_Pillar, Supported):
    pass


class FormatAdvice(_Format, Supported):
    pass


class TrendingTopic(_TrendingTopic, Supported):
    pass


class CompetitorPattern(_CompetitorPattern, Supported):
    pass


class Frequency(_Frequency, Supported):
    pass


class PlatformAdvice(_PlatformAdvice, Supported):
    pass


class Opportunity(_Opportunity, Supported):
    pass


class PostingWindow(_Strict):
    """When the creator's posts did best. Calculated by us and not by a model."""

    platform: Platform
    # Such as "18:00" and "21:00", in `timezone`.
    start: str
    end: str
    timezone: str
    # The posts that were compared.
    evidence: list[str]


class CalendarEntry(_Entry, Supported):
    date: date
    weekday: str
    # None unless the creator's own data supports one.
    posting_time: PostingWindow | None


class UsedReport(_Strict):
    report_id: UUID
    report_type: ReportType
    # Reports of agents with memory were themselves influenced by memories.
    agent_name: str
    created_at: datetime


class StrategyResult(_Strict):
    """The output of the agent, with or without memories.

    All texts are suggestions of a model. What was observed is in the evidence of the
    report `report_id`. It is certain that the evidence exists, but not that it proves a
    text. There are no numbers and titles of platforms here, because they must be
    deletable.
    """

    report_id: UUID

    summary: list[SupportedStatement]
    audience: list[SupportedStatement]
    pillars: list[Pillar]
    formats: list[FormatAdvice]
    trending_topics: list[TrendingTopic]
    competitor_patterns: list[CompetitorPattern]
    posting_frequency: list[Frequency]
    platform_recommendations: list[PlatformAdvice]
    growth_opportunities: list[Opportunity]

    # Seven days, both included.
    calendar_start: date
    calendar_end: date
    calendar: list[CalendarEntry]
    days_without_content: list[date]
    posting_times: list[PostingWindow]

    # Which data did not exist.
    missing_data: list[str]
    # What restricts the data that did, and what was left out.
    limitations: list[str]
    used_reports: list[UsedReport]
    memory_count: int


# The endpoints


class StrategyRequest(_Strict):
    """Has no user or profile: they always come from the current user."""

    user_request: Annotated[str, paragraph(20_000)] = (
        "Create a content strategy and a content calendar for the coming week."
    )
    agent_name: Literal["strategy", "strategy_without_memory"] = Field(
        default="strategy",
        description="The second one gets the same data, but no memories, for comparisons.",
    )


class StrategyReportSummary(BaseModel):
    id: UUID
    # Its steps are at /api/v1/workflows/{workflow_id}/history.
    workflow_id: UUID | None
    agent_name: str
    title: str
    calendar_start: date
    calendar_end: date
    created_at: datetime


class StrategyReportPage(BaseModel):
    items: list[StrategyReportSummary]
    total: int = Field(description="How many reports there are, on all pages")
    limit: int
    offset: int


class Evidence(BaseModel):
    """What a label in the strategy stands for."""

    label: str
    basis: Basis
    # What it is: the field of the profile, or the kind of finding or of data.
    kind: str
    # What trend research found. A model wrote it, about the sources in `data`.
    finding: str | None = None
    # The report that it comes from.
    report_id: UUID | None = None
    data: list[dict[str, Any]] = Field(
        default=[],
        description="The platform's own values in `raw`, those that CreatorOS"
        " calculated in `calculated`, or the public sources of a finding. Data that was"
        ' removed since has only `"expired": true`.',
    )


class StrategyReport(StrategyReportSummary):
    # Markdown. It refers to `evidence` by label.
    content: str
    strategy: StrategyResult
    evidence: list[Evidence]
    # By platform and name, what the raw and the calculated values mean.
    metrics: dict[Platform, dict[str, str]]
    calculations: dict[Platform, dict[str, str]]
