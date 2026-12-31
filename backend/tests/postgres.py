"""Helpers for the tests that use a real PostgreSQL server."""

import asyncio
import os
from collections.abc import Awaitable, Callable

import pytest
from sqlalchemy import pool, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.engine import create_engine
from app.services.infrastructure import Infrastructure

needs_postgres = pytest.mark.skipif(
    os.environ.get("RUN_POSTGRES_TESTS") != "1", reason="RUN_POSTGRES_TESTS is not 1"
)

Work = Callable[[AsyncSession], Awaitable[None]]


async def run_on_server(settings: Settings, statement: str) -> None:
    engine = create_engine(
        settings, poolclass=pool.NullPool, isolation_level="AUTOCOMMIT"
    )
    async with engine.connect() as connection:
        await connection.execute(text(statement))
    await engine.dispose()


def run(settings: Settings, work: Work) -> None:
    async def main() -> None:
        infrastructure = Infrastructure(settings)
        try:
            async with infrastructure.session_factory() as session:
                await work(session)
        finally:
            await infrastructure.close()

    asyncio.run(main())
