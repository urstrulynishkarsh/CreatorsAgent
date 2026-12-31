"""Creates the async engine, for both the API and Alembic."""

from typing import Any

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.config import Settings

CONNECT_TIMEOUT_SECONDS = 5


def create_engine(settings: Settings, **options: Any) -> AsyncEngine:
    """Build an engine. It does not connect until first used."""
    return create_async_engine(
        # URL.create escapes special characters in the password.
        URL.create(
            "postgresql+psycopg",
            username=settings.postgres_user,
            password=settings.postgres_password.get_secret_value(),
            host=settings.postgres_host,
            port=settings.postgres_port,
            database=settings.postgres_db,
        ),
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
        # Keeps query values, such as personal data, out of errors and logs.
        hide_parameters=True,
        **options,
    )
