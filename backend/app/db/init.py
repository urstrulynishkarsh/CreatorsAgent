"""Sets up or updates the database. Run from backend/ with: python -m app.db.init

Safe to repeat: it only applies migrations that have not run yet, and never drops
anything. The API does not call this; run it once after installing or updating.
"""

import asyncio
import logging
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import pool, text
from sqlalchemy.exc import SQLAlchemyError

from app.agents.orchestration.checkpoint import create_checkpoint_tables
from app.config import Settings, get_settings
from app.db.engine import create_engine
from app.logging_config import configure_logging

logger = logging.getLogger(__name__)

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"


class DatabaseNotReady(Exception):
    """The database cannot be set up. The message says what to do."""


async def check_database(settings: Settings) -> None:
    """Confirm that the server answers and has pgvector, without changing anything."""
    engine = create_engine(settings, poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            has_pgvector = await connection.scalar(
                text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
            )
    except (SQLAlchemyError, OSError) as error:
        raise DatabaseNotReady(
            f"Cannot connect to PostgreSQL at {settings.postgres_host}:"
            f"{settings.postgres_port}. Check that it is running and that the"
            f" POSTGRES_ settings are correct. {type(error).__name__}: {error}"
        ) from error
    finally:
        await engine.dispose()
    if not has_pgvector:
        raise DatabaseNotReady(
            "This PostgreSQL server does not have pgvector. Use the image in"
            " infrastructure/docker-compose.yml, or install the extension."
        )


def initialize_database(settings: Settings) -> None:
    asyncio.run(check_database(settings))
    command.upgrade(Config(ALEMBIC_INI), "head")
    # LangGraph has its own migrations for the tables that hold workflow states.
    asyncio.run(create_checkpoint_tables(settings))


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    try:
        initialize_database(settings)
    except DatabaseNotReady as error:
        logger.error("%s", error)
        return 1
    logger.info("Database is up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
