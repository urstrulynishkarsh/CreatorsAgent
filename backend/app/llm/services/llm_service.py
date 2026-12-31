"""The one way for the rest of the application to use a language model."""

import asyncio
import json
import logging
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import aclosing
from typing import Any, TypeVar
from urllib.parse import urlsplit
from uuid import UUID

import httpx2
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field
from referencing import Registry

from app.config import LOCAL_HOSTS, Settings
from app.llm.base import LLMProvider
from app.llm.exceptions import (
    LLMError,
    LLMInvalidOutputError,
    LLMModelNotAllowedError,
    LLMNotConfiguredError,
    LLMOutputTooLongError,
)
from app.llm.factory import create_provider
from app.llm.schemas import (
    FinishReason,
    LLMRequest,
    LLMResponse,
    Message,
    Picture,
    ProviderHealth,
    StreamChunk,
)
from app.llm.services.token_tracker import TokenTracker

logger = logging.getLogger(__name__)

T = TypeVar("T")

CONNECT_TIMEOUT_SECONDS = 5.0
# For listing models, which involves no generation.
INFO_TIMEOUT_SECONDS = 10.0
# Doubles with every retry.
RETRY_DELAY_SECONDS = 0.5


class GenerationOptions(BaseModel):
    """What a caller may choose. Anything left out comes from the settings."""

    model_config = ConfigDict(extra="forbid")

    system_prompt: str | None = None
    model: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_output_tokens: int | None = Field(default=None, ge=1)


class LLMService:
    """Create one for the application's lifetime, since it keeps connections open."""

    def __init__(
        self, settings: Settings, client: httpx2.AsyncClient | None = None
    ) -> None:
        self._settings = settings
        # Requests have their own time limit, so only connecting is limited here.
        # Redirects are not followed, so requests reach only the configured server.
        self._client = client or httpx2.AsyncClient(
            timeout=httpx2.Timeout(None, connect=CONNECT_TIMEOUT_SECONDS)
        )
        self._tracker = TokenTracker(settings.llm_pricing)
        self._provider: LLMProvider | None = None

    async def close(self) -> None:
        await self._client.aclose()

    @property
    def default_model(self) -> str | None:
        return self._settings.llm_model or None

    def is_allowed(self, model: str) -> bool:
        return bool(model) and (
            model == self._settings.llm_model
            or model in self._settings.llm_allowed_models
        )

    def external_host(self, model: str) -> str | None:
        """Where the prompts for this model go, or None if they stay on this machine."""
        match self._settings.llm_provider:
            case "gemini":
                return "generativelanguage.googleapis.com"
            case "openai":
                host = urlsplit(self._settings.openai_base_url).hostname
            case "ollama":
                if model.endswith("cloud"):  # Ollama passes these on.
                    return "ollama.com"
                host = urlsplit(self._settings.ollama_base_url).hostname
        return None if host in LOCAL_HOSTS else host

    async def generate_text(
        self,
        prompt: str | list[Message],
        options: GenerationOptions | None = None,
        *,
        user_id: UUID | None = None,
    ) -> LLMResponse:
        request = self._request(prompt, options)
        response = await self._retrying(request, self._get_provider().generate)
        return self._track(request, response, user_id)

    async def generate_json(
        self,
        prompt: str | list[Message],
        schema: dict[str, Any],
        options: GenerationOptions | None = None,
        *,
        user_id: UUID | None = None,
        pictures: Sequence[Picture] = (),
    ) -> tuple[Any, LLMResponse]:
        """Return the parsed answer, which is certain to match the JSON Schema.

        Pictures need a model that understands them. Others may invent an answer.
        """
        request = self._request(prompt, options, schema, pictures)
        response = await self._retrying(
            request, self._get_provider().generate_structured
        )
        # Before checking the answer, because an unusable one also costs money.
        response = self._track(request, response, user_id)
        try:
            data = json.loads(response.text)
            # Without this registry, a $ref could make us fetch any URL.
            Draft202012Validator(schema, registry=Registry()).validate(data)
        except Exception as error:
            # Neither the answer nor the error, which quotes it, may be logged.
            logger.warning(
                "LLM answer does not match the schema",
                extra={
                    "request_id": request.request_id,
                    "finish_reason": response.finish_reason,
                    "error": type(error).__name__,
                },
            )
            if response.finish_reason == FinishReason.LENGTH:
                raise LLMOutputTooLongError from error
            raise LLMInvalidOutputError from error
        return data, response

    async def generate_stream(
        self,
        prompt: str | list[Message],
        options: GenerationOptions | None = None,
        *,
        user_id: UUID | None = None,
    ) -> AsyncIterator[StreamChunk]:
        """Wait for the first chunk, and return an iterator over all of them.

        Errors before the first chunk are retried and raised here. Later ones are
        raised by the iterator, since text that was already passed on cannot be undone.
        """
        request = self._request(prompt, options)
        provider = self._get_provider()
        started = time.perf_counter()

        async def start(
            attempt: LLMRequest,
        ) -> tuple[AsyncIterator[StreamChunk], StreamChunk]:
            stream = provider.stream(attempt)
            return stream, await anext(stream)

        stream, first = await self._retrying(request, start)
        return self._continue_stream(request, stream, first, started, user_id)

    async def list_models(self) -> list[str]:
        return await self._get_provider().list_models(INFO_TIMEOUT_SECONDS)

    async def check_provider_health(self) -> ProviderHealth:
        """Never raises LLMError: a problem is part of the answer."""
        try:
            if self.default_model is None:
                raise LLMNotConfiguredError
            provider = self._get_provider()
        except LLMNotConfiguredError as error:
            return ProviderHealth(
                provider=self._settings.llm_provider,
                model=self.default_model,
                available=False,
                message=error.message,
            )
        return await provider.health_check(self.default_model, INFO_TIMEOUT_SECONDS)

    def _get_provider(self) -> LLMProvider:
        # Not created at startup, so that the application also runs without one.
        if self._provider is None:
            self._provider = create_provider(self._settings, self._client)
        return self._provider

    def _request(
        self,
        prompt: str | list[Message],
        options: GenerationOptions | None,
        schema: dict[str, Any] | None = None,
        pictures: Sequence[Picture] = (),
    ) -> LLMRequest:
        options = options or GenerationOptions()
        model = options.model or self.default_model
        if model is None:
            raise LLMNotConfiguredError
        # Only our own code sends pictures, and only it may use the model for them.
        is_vision = bool(pictures) and model == self._settings.vision_model
        if not is_vision and not self.is_allowed(model):
            raise LLMModelNotAllowedError
        limit = self._settings.llm_max_output_tokens
        if isinstance(prompt, str):
            prompt = [Message(role="user", content=prompt)]
        return LLMRequest(
            model=model,
            messages=prompt,
            pictures=list(pictures),
            system_prompt=options.system_prompt,
            temperature=options.temperature,
            max_output_tokens=min(options.max_output_tokens or limit, limit),
            timeout_seconds=self._settings.llm_timeout_seconds,
            response_schema=schema,
        )

    async def _retrying(
        self, request: LLMRequest, call: Callable[[LLMRequest], Awaitable[T]]
    ) -> T:
        """Repeat after temporary failures. The time limit covers all attempts."""
        deadline = time.monotonic() + request.timeout_seconds
        attempt = 0
        while True:
            remaining = max(deadline - time.monotonic(), 0.001)
            try:
                return await call(
                    request.model_copy(update={"timeout_seconds": remaining})
                )
            except LLMError as error:
                attempt += 1
                # Random, so that waiting clients do not all return at once.
                delay = RETRY_DELAY_SECONDS * 2 ** (attempt - 1) * random.uniform(1, 1.5)
                delay = max(delay, error.retry_after or 0)
                will_retry = (
                    error.retryable
                    and attempt <= self._settings.llm_max_retries
                    and time.monotonic() + delay < deadline
                )
                self._log_failure(request, error, will_retry=will_retry)
                if not will_retry:
                    raise
            await asyncio.sleep(delay)

    async def _continue_stream(
        self,
        request: LLMRequest,
        stream: AsyncIterator[StreamChunk],
        first: StreamChunk,
        started: float,
        user_id: UUID | None,
    ) -> AsyncIterator[StreamChunk]:
        is_recorded = False
        try:
            async with aclosing(stream):
                chunk: StreamChunk | None = first
                while chunk is not None:
                    if chunk.final is not None:
                        final = self._track(request, chunk.final, user_id)
                        chunk = StreamChunk(final=final)
                        is_recorded = True
                    yield chunk
                    chunk = await anext(stream, None)
        except LLMError as error:
            self._log_failure(request, error, will_retry=False)
            raise
        finally:
            if not is_recorded:
                # It broke off, or the caller left. Tokens were used, but not counted.
                partial = LLMResponse(
                    text="",
                    provider=self._settings.llm_provider,
                    model=request.model,
                    usage=None,
                    duration_ms=round((time.perf_counter() - started) * 1000),
                    finish_reason=None,
                    request_id=request.request_id,
                    provider_request_id=None,
                )
                self._track(request, partial, user_id)

    def _track(
        self, request: LLMRequest, response: LLMResponse, user_id: UUID | None
    ) -> LLMResponse:
        record = self._tracker.record(request, response, user_id)
        return response.model_copy(
            update={"estimated_cost_usd": record.estimated_cost_usd}
        )

    def _log_failure(
        self, request: LLMRequest, error: LLMError, *, will_retry: bool
    ) -> None:
        # The provider's message is left out, because it can repeat the prompt.
        logger.warning(
            "LLM request failed",
            extra={
                "request_id": request.request_id,
                "provider": self._settings.llm_provider,
                "model": request.model,
                "error": type(error).__name__,
                "provider_status": error.provider_status,
                "provider_code": error.provider_code,
                "will_retry": will_retry,
            },
        )
