"""Connections to PostgreSQL and Redis, and checks that they work."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import Settings
from app.db.engine import create_engine

logger = logging.getLogger(__name__)

CHECK_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True)
class InfrastructureStatus:
    postgres: bool
    redis: bool

    @property
    def all_up(self) -> bool:
        return self.postgres and self.redis


class Infrastructure:
    """Owns the PostgreSQL engine and Redis client for the application's lifetime.

    Neither connects until first used, so the backend starts even when they are down.
    """

    def __init__(self, settings: Settings) -> None:
        # pool_pre_ping replaces pooled connections that died, for example in a restart.
        self.engine = create_engine(settings, pool_pre_ping=True)
        # Objects stay readable after a commit. Reloading them would need a query,
        # which fails under asyncio.
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)
        self.redis = Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            password=settings.redis_password.get_secret_value() or None,
            # One retry replaces a pooled connection that died. The default of
            # ten would hide the real error behind the check's timeout.
            retry=Retry(NoBackoff(), 1),
        )

    async def check(self) -> InfrastructureStatus:
        """Query both services at the same time. Never raises when one is down."""
        postgres, redis = await asyncio.gather(
            _is_up("PostgreSQL", self._query_postgres),
            _is_up("Redis", self._ping_redis),
        )
        return InfrastructureStatus(postgres=postgres, redis=redis)

    async def close(self) -> None:
        await self.engine.dispose()
        await self.redis.aclose()

    async def _query_postgres(self) -> None:
        async with self.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    async def _ping_redis(self) -> None:
        await self.redis.ping()


async def _is_up(name: str, check: Callable[[], Awaitable[None]]) -> bool:
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
            await check()
    except (SQLAlchemyError, RedisError, OSError) as error:
        # TimeoutError is a subclass of OSError. Logged here, not sent to clients.
        logger.warning("%s check failed: %s: %s", name, type(error).__name__, error)
        return False
    return True
