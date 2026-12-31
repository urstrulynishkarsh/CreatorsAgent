"""What can go wrong when calling a model.

Messages are shown to users, so they never contain the provider's own text, which may
repeat the prompt or describe our account.
"""


class LLMError(Exception):
    message = "The language model request failed."
    # Whether the same request may succeed if it is simply sent again.
    retryable = False

    def __init__(
        self,
        *,
        provider_status: int | None = None,
        provider_code: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(self.message)
        # For our own logs.
        self.provider_status = provider_status
        self.provider_code = provider_code
        # Seconds that the provider asks us to wait.
        self.retry_after = retry_after


class LLMNotConfiguredError(LLMError):
    message = "No language model is configured."


class LLMAccountError(LLMError):
    """The provider refuses our key, or the account has no credit left."""

    message = "The language model is not available."


class LLMModelNotAllowedError(LLMError):
    """The model is not in LLM_MODEL or LLM_ALLOWED_MODELS."""

    message = "This model cannot be used. See GET /api/v1/llm/models."


class LLMModelNotFoundError(LLMError):
    """The model is allowed here, but the provider does not have it."""

    message = "The provider does not have this model."


class LLMInvalidRequestError(LLMError):
    message = "The model does not accept this request. Check its parameters."


class LLMInvalidOutputError(LLMError):
    message = "The model gave an answer that could not be used."


class LLMOutputTooLongError(LLMInvalidOutputError):
    """LLM_MAX_OUTPUT_TOKENS is too low for this answer, or for the model's thinking."""

    message = "The model's answer was longer than the output limit and was cut off."


class LLMTimeoutError(LLMError):
    """Not retried: the time that the caller was willing to wait is over."""

    message = "The language model took too long to answer."


class LLMRateLimitError(LLMError):
    message = "The language model is receiving too many requests. Try again later."
    retryable = True


class LLMUnavailableError(LLMError):
    message = "The language model cannot be reached at the moment."
    retryable = True


def error_for_status(
    status: int, code: str | None = None, retry_after: str | None = None
) -> LLMError:
    """Choose the error for an unsuccessful HTTP response from a provider."""
    kind: type[LLMError]
    if status in (401, 402, 403) or code == "insufficient_quota":
        kind = LLMAccountError
    elif status == 404:
        kind = LLMModelNotFoundError
    elif status == 429:
        kind = LLMRateLimitError
    elif status in (408, 409) or status >= 500:
        kind = LLMUnavailableError
    else:
        kind = LLMInvalidRequestError
    try:
        seconds = float(retry_after) if retry_after else None
    except ValueError:
        seconds = None  # It may also be a date, which providers do not use.
    return kind(provider_status=status, provider_code=code, retry_after=seconds)
