"""The interface of a model provider."""

import asyncio
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing, contextmanager
from typing import ClassVar, Self

import httpx2

from app.config import Settings
from app.llm.exceptions import (
    LLMError,
    LLMInvalidOutputError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from app.llm.schemas import (
    Completion,
    LLMRequest,
    LLMResponse,
    ProviderHealth,
    StreamChunk,
)


class LLMProvider(ABC):
    """Subclasses only translate between our schemas and one provider's API.

    This class adds what they have in common: time limits, durations, and turning
    every failure into an LLMError. Retrying is up to LLMService.
    """

    name: ClassVar[str]

    @classmethod
    @abstractmethod
    def from_settings(cls, settings: Settings, client: httpx2.AsyncClient) -> Self:
        """Raise LLMNotConfiguredError if a required setting is missing."""

    @abstractmethod
    async def _complete(self, request: LLMRequest) -> Completion:
        """Return the whole answer, as JSON if the request has a response_schema."""

    @abstractmethod
    def _stream(self, request: LLMRequest) -> AsyncIterator[Completion]:
        """Yield pieces of text. Other fields may come with any piece."""

    @abstractmethod
    async def _list_models(self) -> list[str]:
        """Return the models that can generate text."""

    @abstractmethod
    def _translate(self, error: Exception) -> LLMError | None:
        """Return our version of an error of the provider's SDK, or None."""

    def _same_model(self, requested: str, listed: str) -> bool:
        return requested == listed

    async def generate(self, request: LLMRequest) -> LLMResponse:
        started = time.perf_counter()
        with self._translated_errors():
            async with asyncio.timeout(request.timeout_seconds):
                completion = await self._complete(request)
        return self._response(request, completion, started)

    async def generate_structured(self, request: LLMRequest) -> LLMResponse:
        """Like generate, for a request with a response_schema.

        The text should be matching JSON, but not every model obeys: check it.
        """
        if request.response_schema is None:
            raise ValueError("generate_structured needs a response_schema")
        return await self.generate(request)

    async def stream(self, request: LLMRequest) -> AsyncIterator[StreamChunk]:
        """Yield the text in pieces, and then one chunk with the whole response."""
        started = time.perf_counter()
        deadline = asyncio.get_running_loop().time() + request.timeout_seconds
        whole = Completion()
        async with aclosing(self._stream(request)) as pieces:
            while True:
                # Only while waiting for the provider, not while the caller works.
                with self._translated_errors():
                    async with asyncio.timeout_at(deadline):
                        piece = await anext(pieces, None)
                if piece is None:
                    break
                changes = piece.model_dump(exclude_none=True, exclude={"text", "usage"})
                whole = whole.model_copy(
                    update=changes
                    | {
                        "text": whole.text + piece.text,
                        "usage": piece.usage or whole.usage,
                    }
                )
                if piece.text:
                    yield StreamChunk(text=piece.text)
        yield StreamChunk(final=self._response(request, whole, started))

    async def list_models(self, timeout_seconds: float) -> list[str]:
        with self._translated_errors():
            async with asyncio.timeout(timeout_seconds):
                return sorted(await self._list_models())

    async def health_check(self, model: str, timeout_seconds: float) -> ProviderHealth:
        """Ask for the list of models, which costs nothing. Never raises LLMError."""
        try:
            models = await self.list_models(timeout_seconds)
        except LLMError as error:
            return ProviderHealth(
                provider=self.name, model=model, available=False, message=error.message
            )
        return ProviderHealth(
            provider=self.name,
            model=model,
            available=True,
            model_available=any(self._same_model(model, item) for item in models),
        )

    def _response(
        self, request: LLMRequest, completion: Completion, started: float
    ) -> LLMResponse:
        return LLMResponse(
            text=completion.text,
            provider=self.name,
            model=completion.model or request.model,
            usage=completion.usage,
            duration_ms=round((time.perf_counter() - started) * 1000),
            finish_reason=completion.finish_reason,
            request_id=request.request_id,
            provider_request_id=completion.provider_request_id,
        )

    @contextmanager
    def _translated_errors(self) -> Iterator[None]:
        try:
            yield
        except LLMError:
            raise
        except TimeoutError as error:
            raise LLMTimeoutError from error
        except Exception as error:
            translated = self._translate(error)
            if translated is None and isinstance(error, httpx2.TransportError):
                translated = LLMUnavailableError()
            if translated is None and isinstance(
                error, AttributeError | LookupError | TypeError | ValueError
            ):
                # The answer did not have the expected structure.
                translated = LLMInvalidOutputError(provider_code=type(error).__name__)
            if translated is None:
                raise
            raise translated from error
