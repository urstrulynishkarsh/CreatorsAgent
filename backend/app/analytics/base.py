"""The interface of a platform whose accounts creators can connect."""

import asyncio
import logging
import random
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import timedelta
from typing import Any, ClassVar

import httpx2
from pydantic import SecretStr

from app.analytics.exceptions import (
    AnalyticsError,
    AnalyticsUnavailableError,
    MissingPermissionError,
)
from app.analytics.schemas import Performance, Period, PlatformAccount, Tokens
from app.models.enums import Platform

logger = logging.getLogger(__name__)

ATTEMPTS = 3
RETRY_SECONDS = 0.5
# If a platform asks us to wait for longer than this, the request fails instead.
MAX_WAIT_SECONDS = 10.0


class AnalyticsProvider(ABC):
    """Translates between our schemas and one platform's official API.

    It gets every token as an argument, and stores none. Whose token to use, and whether
    the creator still agrees, is up to AnalyticsService.
    """

    platform: ClassVar[Platform]
    title: ClassVar[str]
    # Everything we ask for, and all of it is needed. Do not add one without a use.
    scopes: ClassVar[tuple[str, ...]]
    # How long before the end of a token to get a new one.
    refresh_early: ClassVar[timedelta]
    # Whether that also works after the end.
    can_refresh_expired: ClassVar[bool]

    def __init__(
        self, client_id: str, client_secret: SecretStr, client: httpx2.AsyncClient
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._client = client

    @abstractmethod
    def authorization_url(self, state: str, redirect_uri: str) -> str:
        """Where the creator decides whether to give us access."""

    @abstractmethod
    async def exchange_code(self, code: str, redirect_uri: str) -> Tokens:
        """Turn the code that the creator brings back into tokens. It works once."""

    @abstractmethod
    async def refresh(self, tokens: Tokens) -> Tokens:
        """Raise AuthorizationExpiredError if the creator has to connect again."""

    @abstractmethod
    async def revoke(self, tokens: Tokens) -> bool:
        """End our access. Return False if only the creator can do that."""

    @abstractmethod
    async def get_account(self, access_token: SecretStr) -> PlatformAccount:
        """Raise NotEligibleError if the account cannot have analytics."""

    @abstractmethod
    async def get_performance(
        self, access_token: SecretStr, account_id: str, period: Period
    ) -> Performance:
        """Return what the platform reports, with nothing invented or calculated.

        The period of the result can end earlier, if the platform has no data yet.
        """

    async def find_titles(
        self, access_token: SecretStr, content_ids: list[str]
    ) -> dict[str, str]:
        """Return the current titles of the content that still exists.

        Only for platforms in app.analytics.maintenance.MUST_CHECK_CONTENT.
        """
        raise NotImplementedError

    def _check_scopes(self, granted: list[str]) -> None:
        if not set(self.scopes) <= set(granted):
            raise MissingPermissionError

    async def _request(
        self,
        method: str,
        url: str,
        translate: Callable[[httpx2.Response], AnalyticsError],
        *,
        attempts: int = ATTEMPTS,
        **options: Any,
    ) -> dict[str, Any]:
        """Return the JSON object of the answer. Repeats what a retry may solve.

        Tokens can be in the URL and in the answer. So neither is logged, and the
        library's exceptions, which hold the request, are not passed on.
        """
        # The host and the last part of the path, which has no parameters.
        parts = httpx2.URL(url)
        call = f"{parts.host}/{parts.path.rpartition('/')[2]}"
        for attempt in range(1, attempts + 1):
            wait = RETRY_SECONDS * 2 ** (attempt - 1) * random.uniform(1, 1.5)
            try:
                response = await self._client.request(method, url, **options)
                if response.is_success:
                    data = response.json()
                    if isinstance(data, dict):
                        return data
                    raise ValueError
                error = translate(response)
                logger.warning(
                    "Analytics request refused",
                    extra={
                        "platform": self.platform.value,
                        "call": call,
                        "provider_status": response.status_code,
                        "error": type(error).__name__,
                        "attempt": attempt,
                    },
                )
                wait = max(wait, _retry_after(response))
            except (httpx2.RequestError, ValueError) as failure:  # Or not JSON.
                logger.warning(
                    "Analytics request failed",
                    extra={
                        "platform": self.platform.value,
                        "call": call,
                        "error": type(failure).__name__,
                        "attempt": attempt,
                    },
                )
                error = AnalyticsUnavailableError()
            if not error.retryable or attempt == attempts or wait > MAX_WAIT_SECONDS:
                break
            await asyncio.sleep(wait)
        raise error


def _retry_after(response: httpx2.Response) -> float:
    value = response.headers.get("Retry-After", "")
    return float(value) if value.isdecimal() and len(value) < 9 else 0.0
