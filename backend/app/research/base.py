"""The interface of a research provider."""

from abc import ABC, abstractmethod
from typing import ClassVar

from app.research.schemas import ResearchFindings, ResearchQuery


class ResearchProvider(ABC):
    """Gets public information from one source, through its official API."""

    # Stored with every source.
    name: ClassVar[str]
    # For creators, as in "YouTube research".
    title: ClassVar[str]

    @abstractmethod
    async def research(self, query: ResearchQuery) -> ResearchFindings:
        """Return what matches, with nothing invented, or raise a ResearchError.

        A provider that looks up competitors returns the list of those that it found.
        """
