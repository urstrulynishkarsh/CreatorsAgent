"""Records how many tokens each model call used, and what it cost.

Records go to the log. They have no table: agent_runs stores usage too, but describes
the work of an agent, and a plain model call is not that. An agent can copy the usage
and cost of an LLMResponse into its own run.
"""

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel

from app.config import ModelPrice
from app.llm.schemas import FinishReason, LLMRequest, LLMResponse, TokenUsage

logger = logging.getLogger(__name__)


class UsageRecord(BaseModel):
    """Contains no text of the prompt or the answer."""

    timestamp: datetime
    request_id: str
    provider_request_id: str | None
    user_id: UUID | None
    provider: str
    model: str
    # False means that the counts are unknown, not that they are zero.
    usage_available: bool
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    estimated_cost_usd: Decimal | None
    duration_ms: int
    finish_reason: FinishReason | None


class TokenTracker:
    def __init__(self, pricing: Mapping[str, ModelPrice]) -> None:
        self._pricing = pricing

    def record(
        self, request: LLMRequest, response: LLMResponse, user_id: UUID | None
    ) -> UsageRecord:
        usage = response.usage
        record = UsageRecord(
            timestamp=datetime.now(UTC),
            request_id=response.request_id,
            provider_request_id=response.provider_request_id,
            user_id=user_id,
            provider=response.provider,
            model=response.model,
            usage_available=usage is not None,
            input_tokens=usage.input_tokens if usage else None,
            output_tokens=usage.output_tokens if usage else None,
            total_tokens=usage.total_tokens if usage else None,
            # Looked up by the requested name, which is the one in the settings.
            estimated_cost_usd=self.estimate_cost(request.model, usage),
            duration_ms=response.duration_ms,
            finish_reason=response.finish_reason,
        )
        # The log line has its own timestamp.
        logger.info("LLM usage", extra=record.model_dump(exclude={"timestamp"}))
        return record

    def estimate_cost(self, model: str, usage: TokenUsage | None) -> Decimal | None:
        """Return None, not zero, when the usage or the price is unknown."""
        price = self._pricing.get(model)
        if usage is None or price is None:
            return None
        return (
            usage.input_tokens * price.input + usage.output_tokens * price.output
        ) / 1_000_000
