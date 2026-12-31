"""Runs migrations with the application's own settings and models."""

import asyncio
from typing import Any

from alembic import context
from sqlalchemy import Connection, pool, text

import app.models  # noqa: F401  Registers every table on Base.metadata.
from app.config import get_settings
from app.db.base import Base
from app.db.engine import create_engine
from app.db.types import EncryptedSecret
from app.logging_config import configure_logging

# Any fixed number works, as long as nothing else in this database uses it.
MIGRATION_LOCK_ID = 7_305_118_264

# Set only when started from the command line, not from other Python code.
if context.config.cmd_opts is not None:
    configure_logging(get_settings().log_level)


def render_item(kind: str, item: Any, autogen_context: Any) -> str | bool:
    """Write custom types so that migrations do not import application code."""
    if kind == "type" and isinstance(item, EncryptedSecret):
        return "sa.Text()"
    if kind == "type" and type(item).__module__.startswith("pgvector."):
        autogen_context.imports.add("from pgvector.sqlalchemy import Vector")
        return f"Vector({item.dim})"
    return False


def run_offline() -> None:
    """Print the SQL instead of running it (alembic upgrade head --sql)."""
    context.configure(
        dialect_name="postgresql",
        target_metadata=Base.metadata,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        render_item=render_item,
    )
    # One transaction for everything: a failed migration leaves no trace.
    with context.begin_transaction():
        # Makes a second migration process wait instead of running at the same time.
        connection.execute(
            text("SELECT pg_advisory_xact_lock(:id)"), {"id": MIGRATION_LOCK_ID}
        )
        context.run_migrations()


async def run_online() -> None:
    engine = create_engine(get_settings(), poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_online())
