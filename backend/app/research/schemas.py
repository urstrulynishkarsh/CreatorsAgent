"""Research questions and findings in the form shared by all providers."""

import unicodedata
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel


def _printable(text: str) -> str:
    """Remove what PostgreSQL cannot store, so that one odd page does not spoil a report."""
    return "".join(
        " " if unicodedata.category(character) in ("Cc", "Cs") else character
        for character in text
    ).strip()


ForeignText = Annotated[str, AfterValidator(_printable)]


class ResearchQuery(BaseModel):
    # Texts to search for. They are sent to other companies.
    searches: list[str]
    # Handles or public profile URLs, as the creator typed them.
    competitors: list[str] = []
    # Where the creator is active. Empty if they did not say.
    platforms: list[str] = []
    # A BCP 47 tag such as "en" or "pt-BR".
    language: str | None = None
    # Limits what is searched for, but not the latest posts of competitors.
    published_after: datetime


class Source(BaseModel):
    """Something public that was found, with the values that the provider gave.

    Never create one from anything but a provider's answer.
    """

    provider: str
    kind: Literal["video", "channel", "page"]
    url: str
    title: ForeignText
    # Who published it, if the provider says so.
    author: ForeignText | None = None
    # Of web pages.
    domain: str | None = None
    snippet: ForeignText | None = None
    # The first search that found it.
    search: str | None = None
    is_competitor: bool = False
    # For web pages, this is the provider's estimate, or the time of the last update.
    published_at: datetime | None = None
    # When everything here was read, including the counts below.
    retrieved_at: datetime
    # ISO 8601, such as "PT4M13S".
    duration: str | None = None
    tags: list[ForeignText] = []
    # Counts that are hidden or unknown are missing, never zero.
    statistics: dict[str, int] = {}


class ResearchFindings(BaseModel):
    sources: list[Source] = []
    # Those of the query's competitors that were found. None if nobody looked.
    competitors_found: list[str] | None = None
    # What is missing, in words for the creator.
    limitations: list[str] = []
