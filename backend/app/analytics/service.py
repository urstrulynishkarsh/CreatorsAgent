"""The one way to connect accounts, and to read their analytics.

No request is made for an account without the creator's consent. Tokens stay in here:
nothing returns one, and no log line has one.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TypeVar
from uuid import UUID

import httpx2

from app.analytics import oauth
from app.analytics.base import AnalyticsProvider
from app.analytics.exceptions import (
    AccountDisconnectedError,
    AccountNotConnectedError,
    AnalyticsError,
    AnalyticsLimitError,
    AnalyticsNotConfiguredError,
    AnalyticsUnavailableError,
    AuthorizationExpiredError,
    NoAccountError,
)
from app.analytics.providers.instagram import InstagramAnalyticsProvider
from app.analytics.providers.youtube import YouTubeAnalyticsProvider
from app.analytics.schemas import Performance, Period, PlatformAccount, Tokens
from app.config import Settings
from app.models import SocialAccount, User
from app.models.enums import AccountStatus, Platform
from app.services import profiles, social_accounts
from app.services.infrastructure import Infrastructure
from app.services.rate_limit import (
    RateLimit,
    RateLimitExceededError,
    RateLimitUnavailableError,
    count_attempt,
)

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 20.0

# One run makes up to about ten requests to YouTube, and sixty to Instagram.
RUNS_PER_DAY = RateLimit("analytics-day", attempts=20, window_seconds=24 * 60 * 60)

T = TypeVar("T")


@dataclass(frozen=True)
class Connection:
    authorization_url: str
    browser_key: str = field(repr=False)


@dataclass(frozen=True)
class AccountPerformance:
    account_id: UUID
    performance: Performance


class AnalyticsService:
    """Create one for the application's lifetime, since it keeps connections open."""

    def __init__(
        self,
        settings: Settings,
        infrastructure: Infrastructure,
        client: httpx2.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._infrastructure = infrastructure
        self._client = client or httpx2.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS)
        self._providers = create_providers(settings, self._client)

    async def close(self) -> None:
        await self._client.aclose()

    @property
    def is_configured(self) -> bool:
        return bool(self._providers)

    def may_calculate(self, platform: Platform) -> bool:
        """YouTube allows calculated metrics only after its additional policies were
        accepted. Whether they were, only the operator of this application knows."""
        return (
            platform != Platform.YOUTUBE
            or not self._settings.is_deployed
            or self._settings.youtube_derived_metrics_approved
        )

    @property
    def youtube_retention_days(self) -> int:
        """How long YouTube's data in reports may be used."""
        return self._settings.youtube_retention_days

    # Connecting

    async def start_connection(self, user_id: UUID, platform: Platform) -> Connection:
        """Call this only after the creator agreed to the analysis."""
        provider = self._provider(platform)
        pending = await oauth.remember(self._infrastructure.redis, user_id, platform)
        url = provider.authorization_url(pending.state, self._redirect_uri(platform))
        return Connection(url, pending.browser_key)

    async def finish_connection(
        self,
        platform: Platform,
        state: str,
        browser_key: str | None,
        code: str | None,
    ) -> SocialAccount:
        """Without a code, the creator did not agree on the platform."""
        provider = self._provider(platform)
        returned = await oauth.recall(
            self._infrastructure.redis, platform, state, browser_key
        )
        if not code:
            raise AccountNotConnectedError("You did not give access to the account.")

        async def connect() -> tuple[Tokens, PlatformAccount]:
            tokens = await provider.exchange_code(code, self._redirect_uri(platform))
            return tokens, await provider.get_account(tokens.access_token)

        tokens, account = await _guard(provider, connect)
        async with self._infrastructure.session_factory() as session:
            user = await session.get(User, returned.user_id)
            profile = await profiles.get_profile(session, returned.user_id)
            if user is None or not user.is_active or profile is None:
                raise AccountNotConnectedError
            saved = await social_accounts.save_connection(
                session, profile.id, platform, account, tokens, returned.consent_at
            )
        logger.info(
            "Account connected",
            extra={"account_id": saved.id, "platform": platform.value},
        )
        return saved

    async def disconnect(self, profile_id: UUID, account_id: UUID) -> bool | None:
        """Delete the account with its data, and end our access to it.

        Returns whether the platform confirmed the latter, or None if the creator has no
        such account.
        """
        async with self._infrastructure.session_factory() as session:
            accounts = await social_accounts.list_accounts(session, profile_id)
            account = next((item for item in accounts if item.id == account_id), None)
            credentials = await social_accounts.read_credentials(session, account_id)
            if account is None or not await social_accounts.disconnect(
                session, profile_id, account_id
            ):
                return None
        provider = self._providers.get(account.platform)
        if provider is None or credentials is None or credentials.tokens is None:
            return False
        # Afterwards, so that a platform that is down cannot prevent the deletion.
        return await provider.revoke(credentials.tokens)

    # Reading

    async def reserve(self, user_id: UUID) -> None:
        """Count one run of the creator. Call this before any work that costs money."""
        if not self.is_configured:
            raise AnalyticsNotConfiguredError("Analytics are not set up.")
        try:
            await count_attempt(self._infrastructure.redis, RUNS_PER_DAY, str(user_id))
        except RateLimitExceededError:
            raise AnalyticsLimitError from None
        except RateLimitUnavailableError as error:
            raise AnalyticsUnavailableError from error

    async def list_usable(self, profile_id: UUID) -> list[SocialAccount]:
        """Raise NoAccountError if the creator has given no access to any account."""
        async with self._infrastructure.session_factory() as session:
            accounts = await social_accounts.list_accounts(session, profile_id)
        accounts = [item for item in accounts if item.data_consent_at is not None]
        if not accounts:
            raise NoAccountError
        return accounts

    async def get_performance(
        self, profile_id: UUID, period: Period
    ) -> tuple[list[AccountPerformance], list[str]]:
        """Return the numbers of all connected accounts, and what is missing.

        If only some accounts fail, that is a limitation. If all do, it is an error.
        """
        found: list[AccountPerformance] = []
        limitations: list[str] = []
        errors: list[AnalyticsError] = []
        for account in await self.list_usable(profile_id):
            try:
                performance = await self._read_account(account, period)
            except AnalyticsError as error:
                logger.warning(
                    "Analytics of an account failed",
                    extra={
                        "account_id": account.id,
                        "platform": account.platform.value,
                        "error": type(error).__name__,
                    },
                )
                errors.append(error)
                title = PROVIDERS[account.platform].title
                limitations.append(f"{title} is not included: {error.message}")
                continue
            found.append(AccountPerformance(account.id, performance))
        if not found:
            # One that a retry may solve comes first.
            raise max(errors, key=lambda error: error.retryable)
        return found, limitations

    async def _read_account(self, account: SocialAccount, period: Period) -> Performance:
        provider = self._provider(account.platform)
        if account.status != AccountStatus.CONNECTED:
            raise AuthorizationExpiredError
        return await self.with_token(
            account.id,
            provider,
            lambda tokens: provider.get_performance(
                tokens.access_token, account.platform_account_id, period
            ),
        )

    async def recheck(
        self, account: SocialAccount, content_ids: list[str]
    ) -> dict[str, str]:
        """Ask the platform whether the access is still valid, and return the titles of
        the content that still exists."""
        provider = self._provider(account.platform)

        async def check(tokens: Tokens) -> dict[str, str]:
            await provider.get_account(tokens.access_token)
            return await provider.find_titles(tokens.access_token, content_ids)

        return await self.with_token(account.id, provider, check)

    async def with_token(
        self,
        account_id: UUID,
        provider: AnalyticsProvider,
        work: Callable[[Tokens], Awaitable[T]],
    ) -> T:
        tokens, version = await self._get_tokens(account_id, provider)
        try:
            return await _guard(provider, lambda: work(tokens))
        except AuthorizationExpiredError:
            # The token should have been valid. A new one shows whether only that one
            # was refused, or whether the creator removed our access.
            if provider.can_refresh_expired:
                tokens, version = await self._get_tokens(
                    account_id, provider, is_refused=True
                )
                try:
                    return await _guard(provider, lambda: work(tokens))
                except AuthorizationExpiredError:
                    pass
            await self._mark_expired(account_id, version)
            raise

    async def _get_tokens(
        self, account_id: UUID, provider: AnalyticsProvider, *, is_refused: bool = False
    ) -> tuple[Tokens, datetime]:
        """Return tokens that are still valid for a while, renewed if necessary."""
        async with self._infrastructure.session_factory() as session:
            credentials = await social_accounts.read_credentials(session, account_id)
        if credentials is None:
            raise AccountDisconnectedError
        tokens, version = credentials.tokens, credentials.version
        if tokens is None:
            await self._mark_expired(account_id, version)
            raise AuthorizationExpiredError
        left = tokens.expires_at - datetime.now(UTC)
        if left > provider.refresh_early and not is_refused:
            return tokens, version
        if left <= timedelta() and not provider.can_refresh_expired:
            await self._mark_expired(account_id, version)
            raise AuthorizationExpiredError
        try:
            # No connection to the database is held meanwhile.
            renewed = await _guard(provider, lambda: provider.refresh(tokens))
        except AuthorizationExpiredError:
            await self._mark_expired(account_id, version)
            raise
        except AnalyticsError:
            if left > timedelta(minutes=1) and not is_refused:
                return tokens, version  # It can be renewed the next time.
            raise
        async with self._infrastructure.session_factory() as session:
            await social_accounts.save_tokens(session, account_id, version, renewed)
            credentials = await social_accounts.read_credentials(session, account_id)
        if credentials is None:
            raise AccountDisconnectedError
        return renewed, credentials.version

    async def _mark_expired(self, account_id: UUID, version: datetime) -> None:
        async with self._infrastructure.session_factory() as session:
            await social_accounts.mark_expired(session, account_id, version)

    def _provider(self, platform: Platform) -> AnalyticsProvider:
        try:
            return self._providers[platform]
        except KeyError:
            title = PROVIDERS[platform].title
            raise AnalyticsNotConfiguredError(f"{title} is not set up.") from None

    def _redirect_uri(self, platform: Platform) -> str:
        """Must be registered with the platform in exactly this form."""
        return (
            f"{self._settings.api_public_url}/api/v1/accounts/{platform.value}/callback"
        )


async def _guard(provider: AnalyticsProvider, work: Callable[[], Awaitable[T]]) -> T:
    """Turn an answer with an unexpected structure into our error."""
    try:
        return await work()
    except (AttributeError, LookupError, TypeError, ValueError) as error:
        # Only the type, because the text of the exception can quote the answer.
        logger.warning(
            "Analytics answer could not be read",
            extra={"platform": provider.platform.value, "error": type(error).__name__},
        )
    raise AnalyticsError


# Add new ones here, and to create_providers.
PROVIDERS: dict[Platform, type[AnalyticsProvider]] = {
    Platform.YOUTUBE: YouTubeAnalyticsProvider,
    Platform.INSTAGRAM: InstagramAnalyticsProvider,
}


def create_providers(
    settings: Settings, client: httpx2.AsyncClient
) -> dict[Platform, AnalyticsProvider]:
    clients = {
        Platform.YOUTUBE: (settings.google_client_id, settings.google_client_secret),
        Platform.INSTAGRAM: (
            settings.instagram_client_id,
            settings.instagram_client_secret,
        ),
    }
    providers: dict[Platform, AnalyticsProvider] = {}
    for platform, (client_id, client_secret) in clients.items():
        reason = None
        if not client_id or not client_secret.get_secret_value():
            reason = "The OAuth client is not set"
        elif not settings.token_encryption_key.get_secret_value():
            reason = "TOKEN_ENCRYPTION_KEY is not set"
        if reason:
            logger.warning(
                "Analytics are unavailable",
                extra={"platform": platform.value, "reason": reason},
            )
            continue
        providers[platform] = PROVIDERS[platform](client_id, client_secret, client)
    return providers
