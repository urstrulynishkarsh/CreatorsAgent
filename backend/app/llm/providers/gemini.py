"""Google Gemini, through the Google Gen AI SDK."""

from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any, Self

import httpx2
from google import genai
from google.genai import errors, types

from app.config import Settings
from app.llm.base import LLMProvider
from app.llm.exceptions import (
    LLMAccountError,
    LLMError,
    LLMNotConfiguredError,
    error_for_status,
)
from app.llm.schemas import Completion, FinishReason, LLMRequest, TokenUsage

FINISH_REASONS = {
    "STOP": FinishReason.STOP,
    "MAX_TOKENS": FinishReason.LENGTH,
    "SAFETY": FinishReason.CONTENT_FILTER,
    "RECITATION": FinishReason.CONTENT_FILTER,
    "BLOCKLIST": FinishReason.CONTENT_FILTER,
    "PROHIBITED_CONTENT": FinishReason.CONTENT_FILTER,
    "SPII": FinishReason.CONTENT_FILTER,
}


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self, client: genai.Client) -> None:
        self._client = client.aio

    @classmethod
    def from_settings(cls, settings: Settings, client: httpx2.AsyncClient) -> Self:
        key = settings.gemini_api_key.get_secret_value()
        if not key:
            raise LLMNotConfiguredError
        # The SDK does not retry unless told to. LLMService does.
        options = types.HttpOptions(httpx_async_client=client)
        return cls(genai.Client(api_key=key, http_options=options))

    async def _complete(self, request: LLMRequest) -> Completion:
        answer = await self._client.models.generate_content(**_parameters(request))
        return _completion(answer)

    async def _stream(self, request: LLMRequest) -> AsyncIterator[Completion]:
        stream = await self._client.models.generate_content_stream(
            **_parameters(request)
        )
        async with aclosing(stream):
            async for answer in stream:
                yield _completion(answer)

    async def _list_models(self) -> list[str]:
        return [
            model.name.removeprefix("models/")
            async for model in await self._client.models.list()
            if model.name and "generateContent" in (model.supported_actions or [])
        ]

    def _same_model(self, requested: str, listed: str) -> bool:
        return requested.removeprefix("models/") == listed

    def _translate(self, error: Exception) -> LLMError | None:
        if not isinstance(error, errors.APIError):
            return None
        # A wrong key is answered with 400, like an invalid request.
        if "API_KEY_INVALID" in str(error.details):
            return LLMAccountError(
                provider_status=error.code, provider_code="API_KEY_INVALID"
            )
        return error_for_status(error.code or 500, error.status)


def _parameters(request: LLMRequest) -> dict[str, Any]:
    is_json = request.response_schema is not None
    contents = [
        types.Content(
            role="model" if message.role == "assistant" else "user",
            parts=[types.Part(text=message.content)],
        )
        for message in request.messages
    ]
    contents[-1].parts[:0] = [
        part
        for picture in request.pictures
        for part in (
            types.Part(text=picture.label),
            types.Part(
                inline_data=types.Blob(mime_type=picture.mime_type, data=picture.data)
            ),
        )
    ]
    return {
        "model": request.model,
        "contents": contents,
        "config": types.GenerateContentConfig(
            system_instruction=request.system_prompt,
            temperature=request.temperature,
            max_output_tokens=request.max_output_tokens,
            response_mime_type="application/json" if is_json else None,
            response_json_schema=request.response_schema,
        ),
    }


def _completion(answer: types.GenerateContentResponse) -> Completion:
    reason = None
    if answer.candidates:
        if answer.candidates[0].finish_reason:
            reason = FINISH_REASONS.get(
                answer.candidates[0].finish_reason.value, FinishReason.OTHER
            )
    elif answer.prompt_feedback and answer.prompt_feedback.block_reason:
        reason = FinishReason.CONTENT_FILTER
    return Completion(
        text=answer.text or "",
        model=answer.model_version,
        usage=_usage(answer.usage_metadata),
        finish_reason=reason,
        provider_request_id=answer.response_id,
    )


def _usage(usage: Any) -> TokenUsage | None:
    if usage is None or None in (usage.prompt_token_count, usage.total_token_count):
        return None
    return TokenUsage(
        input_tokens=usage.prompt_token_count,
        # Gemini leaves out counts that are zero.
        output_tokens=(usage.candidates_token_count or 0)
        + (usage.thoughts_token_count or 0),
        total_tokens=usage.total_token_count,
    )
