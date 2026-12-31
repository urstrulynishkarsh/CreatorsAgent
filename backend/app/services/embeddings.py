"""The interface that an embedding model will implement. None has been chosen yet."""

from typing import Protocol


class Embedder(Protocol):
    """Turns text into vectors of app.models.agents.EMBEDDING_DIMENSIONS numbers."""

    # Stored with each vector, since those of different models cannot be compared.
    model: str

    async def embed(self, text: str) -> list[float]: ...
