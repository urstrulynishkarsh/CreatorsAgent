"""OpenAI, and other services that offer the same Chat Completions API."""

import json
import logging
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

logger = logging.getLogger(__name__)

FINISH_REASONS = {
    "stop": FinishReason.STOP,
    "length": FinishReason.LENGTH,
    "content_filter": FinishReason.CONTENT_FILTER,
}

# Ways to ask for JSON, from the strictest to one that every service accepts.
JSON_FORMATS = ("json_schema", "json_object", None)


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self, client: openai.AsyncOpenAI) -> None:
        self._client = client
        host = client.base_url.host
        self._is_openai = host == "openai.com" or host.endswith(".openai.com")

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
        needs_help = request.response_schema is not None and not self._is_openai
        if needs_help:
            answer = await self._create_json(request)
        else:
            answer = await self._client.chat.completions.create(**_parameters(request))
        choice = answer.choices[0]
        text = choice.message.content or ""
        if needs_help:
            text = _without_code_block(text)
        return Completion(
            text=text,
            model=answer.model,
            usage=_usage(answer.usage),
            finish_reason=_finish_reason(choice),
            provider_request_id=answer.id,
        )

    async def _create_json(self, request: LLMRequest) -> Any:
        """Ask a service that may not know every response_format.

        It can also ignore the format without an error. So the prompt has the schema
        from the start, which avoids paying for a second answer. Only a refusal leads
        to another request. What was refused is not remembered: the reason can be this
        one schema, and other requests should not get a weaker format for it.
        """
        parameters = _parameters(request)
        schema_format = parameters.pop("response_format")
        instructions = (
            "Answer only with JSON that matches this JSON Schema, without Markdown or "
            f"any other text:\n{json.dumps(request.response_schema, ensure_ascii=False)}"
        )
        system = "\n\n".join(filter(None, (request.system_prompt, instructions)))
        parameters["messages"] = [
            {"role": "system", "content": system},
            *_messages(request),
        ]
        refusal: openai.APIStatusError | None = None
        for name in JSON_FORMATS:
            if name == "json_schema":
                parameters["response_format"] = schema_format
            elif name == "json_object":
                parameters["response_format"] = {"type": name}
            else:
                del parameters["response_format"]
            try:
                return await self._client.chat.completions.create(**parameters)
            except (openai.BadRequestError, openai.UnprocessableEntityError) as error:
                refusal = refusal or error
                # Without the service's message, which can repeat the prompt.
                logger.warning(
                    "LLM request for JSON was refused",
                    extra={
                        "request_id": request.request_id,
                        "model": request.model,
                        "response_format": name,
                        "provider_status": error.status_code,
                    },
                )
        # The format was not the reason, so the first refusal says the most.
        raise refusal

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


def _messages(request: LLMRequest) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [item.model_dump() for item in request.messages]
    if request.pictures:
        parts: list[dict[str, Any]] = []
        for picture in request.pictures:
            url = f"data:{picture.mime_type};base64,{picture.base64}"
            parts.append({"type": "text", "text": picture.label})
            parts.append({"type": "image_url", "image_url": {"url": url}})
        parts.append({"type": "text", "text": messages[-1]["content"]})
        messages[-1]["content"] = parts
    return messages


def _parameters(request: LLMRequest) -> dict[str, Any]:
    messages = _messages(request)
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


def _without_code_block(text: str) -> str:
    """Some models wrap JSON in Markdown, although they are told not to."""
    # Not a regular expression: a strange answer could keep one busy for minutes.
    first, _, rest = text.strip().partition("\n")
    if first.strip().lower() in ("```", "```json") and rest.endswith("```"):
        return rest.removesuffix("```")
    return text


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
