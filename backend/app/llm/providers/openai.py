"""OpenAI, and other services that offer the same Chat Completions API."""

from collections.abc import AsyncIterator
from typing import Any, Self

import httpx2
import openai

from app.config import Settings
from app.llm.base import LLMProvider
from app.llm.exceptions import (
    LLMError,
    LLMNotConfiguredError,
    LLMUnavailableError,
    error_for_status,
)
from app.llm.schemas import Completion, FinishReason, LLMRequest, TokenUsage

FINISH_REASONS = {
    "stop": FinishReason.STOP,
    "length": FinishReason.LENGTH,
    "content_filter": FinishReason.CONTENT_FILTER,
}


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self, client: openai.AsyncOpenAI) -> None:
        self._client = client

    @classmethod
    def from_settings(cls, settings: Settings, client: httpx2.AsyncClient) -> Self:
        key = settings.openai_api_key.get_secret_value()
        if not key:
            raise LLMNotConfiguredError
        return cls(
            openai.AsyncOpenAI(
                api_key=key,
                base_url=settings.openai_base_url,
                http_client=client,
                timeout=client.timeout,
                max_retries=0,  # LLMService retries.
            )
        )

    async def _complete(self, request: LLMRequest) -> Completion:
        answer = await self._client.chat.completions.create(**_parameters(request))
        choice = answer.choices[0]
        return Completion(
            text=choice.message.content or "",
            model=answer.model,
            usage=_usage(answer.usage),
            finish_reason=_finish_reason(choice),
            provider_request_id=answer.id,
        )

    async def _stream(self, request: LLMRequest) -> AsyncIterator[Completion]:
        stream = await self._client.chat.completions.create(
            **_parameters(request), stream=True, stream_options={"include_usage": True}
        )
        async with stream:
            async for chunk in stream:
                # The chunk with the usage has no choices.
                choice = chunk.choices[0] if chunk.choices else None
                yield Completion(
                    text=(choice.delta.content or "") if choice else "",
                    model=chunk.model or None,
                    usage=_usage(chunk.usage),
                    finish_reason=_finish_reason(choice) if choice else None,
                    provider_request_id=chunk.id or None,
                )

    async def _list_models(self) -> list[str]:
        # This includes models for images and speech: the API does not tell them apart.
        return [model.id async for model in self._client.models.list()]

    def _translate(self, error: Exception) -> LLMError | None:
        if isinstance(error, openai.APIStatusError):
            return error_for_status(
                error.status_code, error.code, error.response.headers.get("retry-after")
            )
        if isinstance(error, openai.APIError):  # No connection, or a broken stream.
            return LLMUnavailableError(provider_code=error.code)
        return None


def _parameters(request: LLMRequest) -> dict[str, Any]:
    messages = [message.model_dump() for message in request.messages]
    if request.system_prompt:
        messages.insert(0, {"role": "system", "content": request.system_prompt})
    parameters: dict[str, Any] = {
        "model": request.model,
        "messages": messages,
        "max_completion_tokens": request.max_output_tokens,
    }
    if request.temperature is not None:
        parameters["temperature"] = request.temperature
    if request.response_schema is not None:
        # Strict mode accepts only some schemas, so LLMService checks the answer.
        parameters["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "response",
                "schema": request.response_schema,
                "strict": False,
            },
        }
    return parameters


def _usage(usage: Any) -> TokenUsage | None:
    if usage is None:
        return None
    return TokenUsage(
        input_tokens=usage.prompt_tokens,
        output_tokens=usage.completion_tokens,
        total_tokens=usage.total_tokens,
    )


def _finish_reason(choice: Any) -> FinishReason | None:
    if choice.finish_reason is None:
        return None
    return FINISH_REASONS.get(choice.finish_reason, FinishReason.OTHER)
