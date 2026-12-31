"""Accounts, tokens, and numbers in the form shared by all platforms."""

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr

from app.models.enums import ContentType, Platform
from app.research.schemas import ForeignText

# The platform's values by our name for them. What it did not report is missing, which is
# not the same as zero. The names are explained in METRICS in analysis.py.
Metrics = dict[str, int | float]

# The most that the columns of content_metrics hold.
MAX_COUNT = 2**63 - 1


def read_number(value: Any) -> int | float | None:
    """Return None for anything that cannot be a count or an average.

    Platforms may correct counts afterwards, which can make those of a day negative.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and 0 <= value <= MAX_COUNT else None


@dataclass(frozen=True)
class Tokens:
    """SecretStr keeps them out of logs. Never put one in the state of a workflow."""

    access_token: SecretStr
    refresh_token: SecretStr | None
    expires_at: datetime
    # What the creator allowed, which can be less than we asked for.
    scopes: list[str]


@dataclass(frozen=True)
class PlatformAccount:
    id: str
    username: str | None


class Period(BaseModel):
    """Both days are included."""

    start: date
    end: date

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def before(self) -> "Period":
        """The equally long period that ends the day before this one starts."""
        return Period(
            start=self.start - timedelta(days=self.days),
            end=self.start - timedelta(days=1),
        )

    def contains(self, day: date) -> bool:
        return self.start <= day <= self.end


class ContentPerformance(BaseModel):
    """One video, reel, or post, with the values that the platform gave."""

    platform_content_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,255}$")
    # None if the platform does not say.
    content_type: ContentType | None
    title: ForeignText | None
    url: str | None = Field(pattern=r"^https://")
    published_at: datetime
    # Within the two periods. Empty for platforms that only know totals.
    current: Metrics = {}
    previous: Metrics = {}
    # Since it was published.
    total: Metrics = {}


class Performance(BaseModel):
    """What a platform reported about one account."""

    platform: Platform
    period: Period
    previous_period: Period
    # When the totals were true, which can be days before they were read.
    measured_at: datetime
    retrieved_at: datetime
    # Of the whole account, as calculated by the platform.
    current: Metrics = {}
    previous: Metrics = {}
    by_day: dict[date, Metrics] = {}
    content: list[ContentPerformance] = []
    # What is missing, in words for the creator.
    limitations: list[str] = []


class DataPoint(BaseModel):
    """One thing that statements can refer to, by its label in the report.

    `raw` holds the platform's own values. `calculated` holds ours, which must never be
    presented as the platform's.
    """

    platform: Platform
    # Our id of the account, so that everything about it can be removed.
    account_id: UUID
    kind: Literal[
        "account", "comparison", "weeks", "content", "format", "topic", "ranking"
    ]
    # The title of the content, or what the group or the ranking is.
    name: str | None = None
    period: Period | None = None
    raw: Metrics = {}
    # Of the equally long period before, for content.
    raw_before: Metrics = {}
    calculated: Metrics = {}
    # The labels of other data points: what was compared or grouped, or the order.
    based_on: list[str] = []

    content_type: ContentType | None = None
    published_at: datetime | None = None
    url: str | None = None
    # Of `raw`, if the platform only gives totals since the publication.
    raw_is_total: bool = False
    retrieved_at: datetime
