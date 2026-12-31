"""Models that run on our own machines with Ollama, through its HTTP API."""

import json
from collections.abc import AsyncIterator
from typing import Any, Self

import httpx2

from app.config import Settings
from app.llm.base import LLMProvider
from app.llm.exceptions import LLMError, LLMUnavailableError, error_for_status
from app.llm.schemas import Completion, FinishReason, LLMRequest, TokenUsage

FINISH_REASONS = {"stop": FinishReason.STOP, "length": FinishReason.LENGTH}


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(self, base_url: str, client: httpx2.AsyncClient) -> None:
        self._base_url = base_url
        self._client = client

    @classmethod
    def from_settings(cls, settings: Settings, client: httpx2.AsyncClient) -> Self:
        return cls(settings.ollama_base_url, client)

    async def _complete(self, request: LLMRequest) -> Completion:
        response = await self._client.post(
            f"{self._base_url}/api/chat", json=_body(request, stream=False)
        )
        response.raise_for_status()
        return _completion(response.json())

    async def _stream(self, request: LLMRequest) -> AsyncIterator[Completion]:
        async with self._client.stream(
            "POST", f"{self._base_url}/api/chat", json=_body(request, stream=True)
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if line.strip():
                    yield _completion(json.loads(line))

    async def _list_models(self) -> list[str]:
        response = await self._client.get(f"{self._base_url}/api/tags")
        response.raise_for_status()
        return [model["name"] for model in response.json()["models"]]

    def _same_model(self, requested: str, listed: str) -> bool:
        # Without a tag, Ollama uses "latest".
        return listed in (requested, f"{requested}:latest")

    def _translate(self, error: Exception) -> LLMError | None:
        if isinstance(error, httpx2.HTTPStatusError):
            return error_for_status(error.response.status_code)
        return None


def _body(request: LLMRequest, *, stream: bool) -> dict[str, Any]:
    messages = [message.model_dump() for message in request.messages]
    if request.pictures:
        # Without labels, so the prompt must name them in the same order.
        messages[-1]["images"] = [picture.base64 for picture in request.pictures]
    if request.system_prompt:
        messages.insert(0, {"role": "system", "content": request.system_prompt})
    options: dict[str, Any] = {"num_predict": request.max_output_tokens}
    if request.temperature is not None:
        options["temperature"] = request.temperature
    body = {
        "model": request.model,
        "messages": messages,
        "options": options,
        "stream": stream,
    }
    if request.response_schema is not None:
        body["format"] = request.response_schema
    return body


def _completion(data: dict[str, Any]) -> Completion:
    if "error" in data:  # How a stream reports a failure after it has started.
        raise LLMUnavailableError(provider_code="stream_error")
    reason = data.get("done_reason")
    return Completion(
        text=data["message"].get("content") or "",
        model=data.get("model"),
        usage=_usage(data),
        finish_reason=FINISH_REASONS.get(reason, FinishReason.OTHER)
        if reason
        else None,
    )


def _usage(data: dict[str, Any]) -> TokenUsage | None:
    # Either count can be missing, for example when the prompt was cached.
    input_tokens, output_tokens = data.get("prompt_eval_count"), data.get("eval_count")
    if input_tokens is None or output_tokens is None:
        return None
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
    )
