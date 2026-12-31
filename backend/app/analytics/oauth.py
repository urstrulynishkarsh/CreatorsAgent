"""Remembers in Redis which creator went to a platform to connect an account.

The platform sends the creator's browser back without our access token. Two secrets show
that it is the same creator: the `state` in the address, and a cookie. Without the
cookie, someone could start here, and have another person agree on the platform. That
person's channel would then belong to the wrong account.
"""

import asyncio
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.analytics.exceptions import AccountNotConnectedError, AnalyticsUnavailableError
from app.models.enums import Platform

LIFETIME_SECONDS = 10 * 60
TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True, repr=False)  # No repr, so the secrets cannot be logged.
class Pending:
    state: str
    browser_key: str


@dataclass(frozen=True)
class Returned:
    user_id: UUID
    consent_at: datetime


async def remember(redis: Redis, user_id: UUID, platform: Platform) -> Pending:
    pending = Pending(secrets.token_urlsafe(32), secrets.token_urlsafe(32))
    value = {
        "user_id": str(user_id),
        "platform": platform.value,
        "browser": _hash(pending.browser_key),
        "consent_at": datetime.now(UTC).isoformat(),
    }
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            await redis.set(
                _key(pending.state), json.dumps(value), ex=LIFETIME_SECONDS
            )
    except (RedisError, OSError) as error:  # TimeoutError is an OSError.
        raise AnalyticsUnavailableError from error
    return pending


async def recall(
    redis: Redis, platform: Platform, state: str, browser_key: str | None
) -> Returned:
    """Works once for each state."""
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            found = await redis.getdel(_key(state))
    except (RedisError, OSError) as error:
        raise AnalyticsUnavailableError from error
    if found is None or browser_key is None:
        raise AccountNotConnectedError
    value = json.loads(found)
    if value["platform"] != platform.value or not hmac.compare_digest(
        value["browser"], _hash(browser_key)
    ):
        raise AccountNotConnectedError
    return Returned(
        UUID(value["user_id"]), datetime.fromisoformat(value["consent_at"])
    )


def _key(state: str) -> str:
    # Hashed, so that reading Redis is not enough to finish a connection.
    return f"oauth:{_hash(state)}"


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()
