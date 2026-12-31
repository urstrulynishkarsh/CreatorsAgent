"""Limits how often something may be attempted, counted in Redis."""

import asyncio
import hashlib
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.exceptions import RedisError

TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True)
class RateLimit:
    name: str
    attempts: int
    window_seconds: int


class RateLimitExceededError(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__(f"Retry after {retry_after} seconds")
        self.retry_after = retry_after


class RateLimitUnavailableError(Exception):
    """Redis cannot be reached, so attempts cannot be counted."""


async def count_attempt(redis: Redis, limit: RateLimit, who: str) -> None:
    """Count one attempt by `who`, and raise if there have been too many."""
    # Hashed, so that Redis holds no readable email or IP addresses.
    key = f"rate:{limit.name}:{hashlib.sha256(who.encode()).hexdigest()}"
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            async with redis.pipeline(transaction=True) as pipeline:
                # Starts a window unless one is open. Later attempts do not extend it.
                pipeline.set(key, 0, ex=limit.window_seconds, nx=True)
                pipeline.incr(key)
                pipeline.ttl(key)
                _, count, seconds_left = await pipeline.execute()
    except (RedisError, OSError) as error:  # TimeoutError is an OSError.
        raise RateLimitUnavailableError from error
    if count > limit.attempts:
        raise RateLimitExceededError(retry_after=max(seconds_left, 1))
