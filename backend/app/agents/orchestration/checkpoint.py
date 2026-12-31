"""Saves the state of workflows in PostgreSQL, so that they survive a restart.

LangGraph defines and migrates its own tables. They are in a separate schema, where
Alembic does not see them. They have no foreign keys to ours, so whatever deletes a
creator's data must also call delete_checkpoints.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.engine import CONNECT_TIMEOUT_SECONDS

SCHEMA = "langgraph"
TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")

# A connection is only taken while a state is saved or read, not while agents work.
MAX_CONNECTIONS = 5


def create_serializer() -> JsonPlusSerializer:
    """By default, loading a state imports and calls whatever is named in it.

    None allows only LangGraph's list of harmless types.
    """
    return JsonPlusSerializer(allowed_msgpack_modules=None)


def _connection_options(settings: Settings) -> dict[str, Any]:
    return {
        "host": settings.postgres_host,
        "port": settings.postgres_port,
        "dbname": settings.postgres_db,
        "user": settings.postgres_user,
        "password": settings.postgres_password.get_secret_value(),
        "connect_timeout": CONNECT_TIMEOUT_SECONDS,
        "options": f"-c search_path={SCHEMA}",
        # The checkpointer requires these three.
        "autocommit": True,
        "prepare_threshold": 0,
        "row_factory": dict_row,
    }


@asynccontextmanager
async def open_checkpointer(settings: Settings) -> AsyncIterator[AsyncPostgresSaver]:
    """The checkpointer needs a psycopg pool, so it cannot use the SQLAlchemy engine.

    Does not connect until first used, so the backend starts without a database.
    """
    pool = AsyncConnectionPool(
        kwargs=_connection_options(settings),
        min_size=0,
        max_size=MAX_CONNECTIONS,
        timeout=CONNECT_TIMEOUT_SECONDS,
        # Replaces connections that died, for example in a restart.
        check=AsyncConnectionPool.check_connection,
        open=False,
    )
    await pool.open()
    try:
        yield AsyncPostgresSaver(pool, serde=create_serializer())
    finally:
        await pool.close()


async def create_checkpoint_tables(settings: Settings) -> None:
    """Create or update LangGraph's tables. Safe to repeat."""
    async with await AsyncConnection.connect(
        **_connection_options(settings)
    ) as connection:
        await connection.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
        await AsyncPostgresSaver(connection).setup()


async def delete_checkpoints(session: AsyncSession, user_id: UUID) -> None:
    """Delete the saved states of all of a user's workflows. Does not commit.

    Call this before deleting the runs, which are needed to find them.
    """
    for table in TABLES:
        await session.execute(
            text(
                f"DELETE FROM {SCHEMA}.{table} WHERE thread_id IN ("
                "SELECT agent_runs.id::text FROM agent_runs"
                " JOIN creator_profiles ON creator_profiles.id = creator_profile_id"
                " WHERE creator_profiles.user_id = :user_id)"
            ),
            {"user_id": user_id},
        )
