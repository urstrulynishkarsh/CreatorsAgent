"""Requests and answers in the form shared by all providers."""

import base64
import uuid
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


def json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Return a model's JSON Schema without $ref, which not every provider follows.

    The model must not contain itself.
    """
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def resolve(item: Any) -> Any:
        if isinstance(item, dict):
            if "$ref" in item:
                return resolve(definitions[item["$ref"].rpartition("/")[2]])
            return {key: resolve(child) for key, child in item.items()}
        return [resolve(child) for child in item] if isinstance(item, list) else item

    return resolve(schema)


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class Picture(BaseModel):
    # Shown to the model before the picture, if the provider allows text in between.
    label: str
    mime_type: str
    data: bytes = Field(repr=False)

    @property
    def base64(self) -> str:
        return base64.b64encode(self.data).decode()


class LLMRequest(BaseModel):
    model: str = Field(min_length=1)
    messages: list[Message] = Field(min_length=1)
    # They belong to the last message, and come before its text.
    pictures: list[Picture] = []
    system_prompt: str | None = None
    # None leaves it to the model. Some models accept no other value.
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_output_tokens: int = Field(ge=1)
    timeout_seconds: float = Field(gt=0)
    # A JSON Schema that the answer must match.
    response_schema: dict[str, Any] | None = None
    request_id: str = Field(default_factory=lambda: uuid.uuid4().hex)


class FinishReason(StrEnum):
    STOP = "stop"
    LENGTH = "length"  # Cut off at max_output_tokens.
    CONTENT_FILTER = "content_filter"
    OTHER = "other"


class TokenUsage(BaseModel):
    """Counts reported by the provider. Never estimate them."""

    input_tokens: int
    # Includes hidden reasoning, which providers also charge as output.
    output_tokens: int
    total_tokens: int


class Completion(BaseModel):
    """What a provider module returns: a whole answer, or one piece of a stream."""

    text: str = ""
    model: str | None = None
    usage: TokenUsage | None = None
    finish_reason: FinishReason | None = None
    provider_request_id: str | None = None


class LLMResponse(BaseModel):
    text: str
    provider: str
    # The version that the provider reports, which can be more exact than the request.
    model: str
    # None when the provider did not report it.
    usage: TokenUsage | None
    duration_ms: int
    finish_reason: FinishReason | None
    # Ours, and also in the logs.
    request_id: str
    provider_request_id: str | None
    # None without usage or without a price in LLM_PRICING.
    estimated_cost_usd: Decimal | None = None


class StreamChunk(BaseModel):
    """A piece of text or, as the last chunk, the whole response."""

    text: str = ""
    final: LLMResponse | None = None


class ProviderHealth(BaseModel):
    provider: str
    model: str | None
    available: bool
    # None when the provider could not be asked.
    model_available: bool | None = None
    message: str | None = None
