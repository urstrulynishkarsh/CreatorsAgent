"""What the analytics agent asks a model for, what it returns, and connected accounts."""

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import Platform


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PeriodPlan(_Strict):
    """Text, because not every model writes valid dates. The agent checks them."""

    start: str
    end: str


class TopicDraft(_Strict):
    name: str
    # Labels of videos and posts, such as "d7".
    content: list[str]


class TopicPlan(_Strict):
    topics: list[TopicDraft]


class Statement(_Strict):
    text: str
    # Labels of the data that shows it.
    evidence: list[str]


class _Recommendation(_Strict):
    action: str
    reason: str
    evidence: list[str]


class RecommendationDraft(_Recommendation):
    # Labels of the memories that it is based on, such as "m2".
    memories: list[str]


class Recommendation(_Recommendation):
    memory_ids: list[UUID]


class PerformanceAnalysis(_Strict):
    """The answer of the model, before it is checked."""

    summary: list[Statement]
    patterns: list[Statement]
    recommendations: list[RecommendationDraft]
    # What the data cannot answer.
    open_questions: list[str]


class DataGroup(_Strict):
    """A topic or a ranking, calculated by us and not by a model."""

    name: str
    platform: Platform
    # The label of its data, and those of the content in it.
    data: str
    content: list[str]


class AnalyticsResult(_Strict):
    """The output of the agent, with or without memories.

    It has no numbers and no titles, only the labels of the data in the report
    `report_id`. There they can be removed when the creator disconnects the account.
    """

    report_id: UUID
    # As requested. The data of a platform can end earlier, which the report says.
    start: date
    end: date
    platforms: list[Platform]

    # From the model. It is certain that the evidence exists and is about one account,
    # but not that it proves the text.
    summary: list[Statement]
    patterns: list[Statement]
    recommendations: list[Recommendation]
    open_questions: list[str]

    # From our calculations.
    topics: list[DataGroup]
    rankings: list[DataGroup]
    limitations: list[str]
    content_count: int
    memory_count: int


class AnalyticsReport(BaseModel):
    """One report with the numbers that it refers to."""

    id: UUID
    agent_run_id: UUID | None
    title: str
    # Markdown. It refers to `data` by label.
    content: str
    data: list[dict[str, Any]] = Field(
        description="`raw` holds the platform's own values, and `calculated` holds"
        " those that CreatorOS calculated from them. After its data was removed, an"
        ' entry has only `"expired": true`.'
    )
    # By platform and name, what the raw and the calculated values mean.
    metrics: dict[Platform, dict[str, str]]
    calculations: dict[Platform, dict[str, str]]
    created_at: datetime
    updated_at: datetime


class ConnectRequest(_Strict):
    agree_to_analysis: Literal[True] = Field(
        description="The creator agrees that CreatorOS reads and stores the account's"
        " analytics, and gives them to the configured language model."
    )


class ConnectionStart(BaseModel):
    authorization_url: str
    expires_in: int = Field(description="Seconds in which to finish")


class DisconnectResult(BaseModel):
    access_revoked: bool = Field(
        description="Whether the platform confirmed the end of our access. If not, the"
        " creator should also remove CreatorOS in the settings of the platform."
    )
