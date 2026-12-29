"""Application settings, read from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

# The .env file lives at the repository root so Docker Compose can share it.
# In a container this file does not exist and Compose supplies the variables.
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    """Real environment variables take precedence over values in .env."""

    # .env also holds values only Compose needs, so unknown keys are ignored.
    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore")

    app_name: str = "CreatorOS API"
    app_version: str = "0.1.0"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # Written as a JSON list in the environment.
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    # These ports match the ones Compose publishes on this machine.
    postgres_host: str = "localhost"
    postgres_port: int = 5433
    redis_host: str = "localhost"
    redis_port: int = 6380


@lru_cache
def get_settings() -> Settings:
    """Build the settings once and reuse them."""
    return Settings()
