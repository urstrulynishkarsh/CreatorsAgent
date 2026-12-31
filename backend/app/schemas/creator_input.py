"""Bodies of the requests that create or change a creator's profile and memories.

Unknown fields are refused, including user_id: the owner is always the current user.
PostgreSQL cannot store the character NUL, so every text field refuses it.
"""

import json
import re
from typing import Annotated, Any, Self
from urllib.parse import urlsplit
from zoneinfo import available_timezones

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.models.enums import ContentType, MemoryKind, MemoryStatus, Platform
from app.schemas.agents import CreatorMemoryRead

MAX_DETAILS_LENGTH = 8_000
MAX_DETAILS_DEPTH = 5


def line(max_length: int) -> StringConstraints:
    """One line of text, without control characters."""
    return StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=max_length,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    )


def paragraph(max_length: int) -> StringConstraints:
    """Text that may contain line breaks."""
    return StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=max_length,
        pattern=r"^[^\x00]+$",
    )


def without_duplicates(values: list[Any]) -> list[Any]:
    return list(dict.fromkeys(values))


def check_timezone(value: str) -> str:
    if value not in available_timezones():
        raise ValueError("Use an IANA time zone name, such as Asia/Kolkata")
    return value


def check_competitor(value: str) -> str:
    if re.fullmatch(r"@?\w[\w.-]*", value):
        return value
    url = urlsplit(value)
    if (
        url.scheme not in ("http", "https")
        or "." not in (url.hostname or "")
        or "@" in url.netloc  # A username or password.
        or re.search(r"\s", value)
    ):
        raise ValueError("Use a handle such as @name, or a public http(s) profile URL")
    return value


def check_json(
    value: dict[str, Any], *, max_length: int, max_depth: int
) -> dict[str, Any]:
    """Refuse what PostgreSQL cannot store as JSONB, and anything very large."""

    def check(item: Any, depth: int) -> None:
        if depth > max_depth:
            raise ValueError(f"Use at most {max_depth} levels of nesting")
        if isinstance(item, str) and "\x00" in item:
            raise ValueError("Text must not contain NUL characters")
        if isinstance(item, dict):
            for key, child in item.items():
                check(key, depth)
                check(child, depth + 1)
        elif isinstance(item, list):
            for child in item:
                check(child, depth + 1)

    check(value, 0)
    try:
        # Refuses NaN and infinity. Encoding refuses incomplete surrogate pairs.
        text = json.dumps(value, allow_nan=False, ensure_ascii=False)
        text.encode()
    except ValueError:
        raise ValueError("Contains a value that is not valid JSON") from None
    if len(text) > max_length:
        raise ValueError(f"Use at most {max_length} characters of JSON")
    return value


def check_details(value: dict[str, Any]) -> dict[str, Any]:
    return check_json(
        value, max_length=MAX_DETAILS_LENGTH, max_depth=MAX_DETAILS_DEPTH
    )


ShortList = Annotated[
    list[Annotated[str, line(200)]],
    Field(max_length=30),
    AfterValidator(without_duplicates),
]
Competitor = Annotated[str, line(300), AfterValidator(check_competitor)]
MemoryContent = Annotated[str, paragraph(5_000)]
Confidence = Annotated[
    float | None,
    Field(ge=0, le=1, allow_inf_nan=False, description="From 0 to 1"),
]
Details = Annotated[dict[str, Any], AfterValidator(check_details)]


class CreatorProfileWrite(BaseModel):
    """A whole profile. Optional fields that are left out are saved as empty."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "name": "Nia Cooks",
                "niche": "Vegetarian cooking",
                "bio": "Weeknight recipes for people who are short on time.",
                "target_audience": "Working parents aged 25 to 40",
                "brand_voice": "Warm, practical, lightly humorous",
                "preferred_language": "en",
                "posting_frequency": "2 videos and 4 reels a week",
                "primary_platforms": ["youtube", "instagram"],
                "preferred_formats": ["video", "reel"],
                "content_goals": ["Reach 50,000 subscribers"],
                "topics_to_avoid": ["Crash diets"],
                "competitors": ["@another_cook", "https://www.youtube.com/@third"],
                "timezone": "Asia/Kolkata",
            }
        },
    )

    name: Annotated[str, line(200)]
    niche: Annotated[str, line(200)] | None = None
    bio: Annotated[str, paragraph(2_000)] | None = None
    target_audience: Annotated[str, paragraph(2_000)] | None = None
    brand_voice: Annotated[str, paragraph(2_000)] | None = Field(
        default=None, description="Tone and brand voice"
    )
    preferred_language: (
        Annotated[
            str,
            StringConstraints(
                max_length=35, pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$"
            ),
        ]
        | None
    ) = Field(default=None, description="A BCP 47 tag such as en or pt-BR")
    posting_frequency: Annotated[str, line(200)] | None = None
    primary_platforms: Annotated[
        list[Platform], Field(max_length=20), AfterValidator(without_duplicates)
    ] = []
    preferred_formats: Annotated[
        list[ContentType], Field(max_length=20), AfterValidator(without_duplicates)
    ] = []
    content_goals: ShortList = []
    topics_to_avoid: ShortList = []
    competitors: Annotated[
        list[Competitor], Field(max_length=30), AfterValidator(without_duplicates)
    ] = Field(default=[], description="Handles or public profile URLs")
    timezone: Annotated[str, AfterValidator(check_timezone)] = "UTC"


class CreatorMemoryCreate(BaseModel):
    """The source is not accepted: a memory saved here always comes from the creator."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "kind": "rejected_suggestion",
                "content": "Does not want titles written as questions.",
                "confidence": 0.9,
                "details": {"suggested_title": "Is this the best dal ever?"},
            }
        },
    )

    kind: MemoryKind
    content: MemoryContent
    confidence: Confidence = None
    details: Details = {}


class CreatorMemoryUpdate(BaseModel):
    """Only the given fields change. `details` is replaced as a whole, not merged."""

    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"example": {"status": "archived"}}
    )

    # These may be left out but not set to null, so None is not in their types.
    kind: MemoryKind = None
    content: MemoryContent = None
    status: MemoryStatus = None
    details: Details = None
    confidence: Confidence = None

    @model_validator(mode="after")
    def check_not_empty(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Give at least one field to change")
        return self


class CreatorMemoryPage(BaseModel):
    items: list[CreatorMemoryRead]
    total: int = Field(description="How many memories match, on all pages")
    limit: int
    offset: int
