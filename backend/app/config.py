"""Application settings, read from environment variables."""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The .env file lives at the repository root so Docker Compose can share it.
# In a container this file does not exist and Compose supplies the variables.
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"

# HS256 needs a key at least as long as its 256-bit output.
MIN_JWT_SECRET_LENGTH = 32

# Traffic to these stays on this machine, so it does not need HTTPS.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}


class ModelPrice(BaseModel):
    """US dollars per million tokens."""

    input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)


class Settings(BaseSettings):
    """Real environment variables take precedence over values in .env."""

    # .env also holds values only Compose needs, so unknown keys are ignored.
    # Validation errors leave out the rejected values, which may be secrets.
    model_config = SettingsConfigDict(
        env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True
    )

    app_name: str = "CreatorOS API"
    app_version: str = "0.1.0"
    app_env: Literal["development", "test", "staging", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # Written as a JSON list in the environment.
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    # These ports match the ones Compose publishes on this machine.
    postgres_host: str = "localhost"
    postgres_port: int = 5433
    postgres_db: str = "creatoros"
    postgres_user: str = "creatoros"
    # SecretStr keeps passwords out of logs and reprs.
    postgres_password: SecretStr = SecretStr("")
    # A Fernet key that encrypts OAuth tokens. Needed to connect accounts.
    token_encryption_key: SecretStr = SecretStr("")
    # Signs access tokens. Without it, the authentication endpoints return 503.
    jwt_secret_key: SecretStr = SecretStr("")
    access_token_minutes: int = Field(default=15, ge=1, le=60)
    # How long a login lasts. Refreshing does not extend it.
    refresh_token_days: int = Field(default=30, ge=1, le=90)
    redis_host: str = "localhost"
    redis_port: int = 6380
    redis_password: SecretStr = SecretStr("")

    # Language models. Without a model, and a key where one is needed, the
    # endpoints that generate text return 503.
    llm_provider: Literal["gemini", "openai", "ollama"] = "ollama"
    llm_model: str = ""
    # Models that clients may ask for besides llm_model. Prices can differ a
    # hundredfold, so they cannot choose freely. A JSON list.
    llm_allowed_models: list[str] = []
    # For one request, including retries.
    llm_timeout_seconds: float = Field(default=60, ge=1, le=600)
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    # Used when a request gives no limit, and the most that it can ask for.
    llm_max_output_tokens: int = Field(default=2048, ge=1, le=100_000)
    # A JSON object: {"model": {"input": 1.5, "output": 6}}. Models that are not in
    # it have no cost estimate.
    llm_pricing: dict[str, ModelPrice] = {}
    gemini_api_key: SecretStr = SecretStr("")
    openai_api_key: SecretStr = SecretStr("")
    # Another service with the same API can be used instead. It receives the key
    # and every prompt.
    openai_base_url: str = "https://api.openai.com/v1"
    ollama_base_url: str = "http://localhost:11434"

    # Research in public sources. The trend research agent needs at least one key.
    youtube_api_key: SecretStr = SecretStr("")
    # Set this only after YouTube has accepted the use case. Its policies do not allow
    # combining data of different channels by default, so without it, staging and
    # production do no research on YouTube. See the README.
    youtube_cross_channel_approved: bool = False
    # YouTube allows at most 30. One day less leaves time for the cleanup.
    youtube_retention_days: int = Field(default=28, ge=1, le=29)
    tavily_api_key: SecretStr = SecretStr("")

    # Analytics of accounts that creators connect. Each platform needs its own OAuth
    # client, and all of them need TOKEN_ENCRYPTION_KEY. See the README.
    # Where browsers reach this API. The platforms send creators back to it.
    api_public_url: str = "http://localhost:8000"
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    instagram_client_id: str = ""
    instagram_client_secret: SecretStr = SecretStr("")
    # Set this only after accepting YouTube's additional policies for derived metrics.
    # Without it, staging and production show YouTube's own numbers, but calculate
    # nothing from them.
    youtube_derived_metrics_approved: bool = False

    # Analysis of videos that creators upload. FFmpeg must be installed. What is not set
    # up here is left out, and nothing is sent anywhere without the creator's agreement.
    # Uploaded files. In Docker, this is a volume.
    media_path: Path = ENV_FILE.parent / "media"
    video_max_upload_mb: int = Field(default=500, ge=1, le=20_000)
    # For all videos of one creator together.
    video_max_total_mb: int = Field(default=5_000, ge=1)
    video_max_duration_seconds: int = Field(default=30 * 60, ge=1, le=4 * 60 * 60)
    # For each start of FFmpeg.
    video_process_timeout_seconds: float = Field(default=300, ge=1, le=1800)
    # Pictures are further apart if there would be more than video_max_frames.
    video_frame_interval_seconds: float = Field(default=5, ge=0.5, le=600)
    video_max_frames: int = Field(default=60, ge=1, le=500)
    video_frames_per_request: int = Field(default=4, ge=1, le=20)
    # A model of llm_provider that understands pictures. A model that does not may invent
    # what it sees, so llm_model is never used without being named here.
    vision_model: str = ""
    # Any service with OpenAI's API for transcriptions, also one on this machine.
    transcription_model: str = ""
    transcription_base_url: str = "https://api.openai.com/v1"
    transcription_api_key: SecretStr = SecretStr("")
    # What the model can answer with. Only the last one tells speakers apart.
    transcription_format: Literal["json", "verbose_json", "diarized_json"] = "json"
    transcription_timeout_seconds: float = Field(default=120, ge=1, le=1800)

    @property
    def is_deployed(self) -> bool:
        return self.app_env in ("staging", "production")

    @field_validator(
        "openai_base_url",
        "ollama_base_url",
        "api_public_url",
        "transcription_base_url",
    )
    @classmethod
    def check_base_url(cls, value: str) -> str:
        url = urlsplit(value)
        if url.scheme not in ("http", "https") or not url.hostname:
            raise ValueError("Use a full URL, such as https://api.example.com/v1")
        if "@" in url.netloc or url.query or url.fragment:
            raise ValueError("The URL must not contain credentials or parameters")
        return value.rstrip("/")

    @model_validator(mode="after")
    def check_openai_is_encrypted(self) -> Self:
        url = urlsplit(self.openai_base_url)
        if url.scheme != "https" and url.hostname not in LOCAL_HOSTS:
            raise ValueError("OPENAI_BASE_URL must use https, to protect the key")
        return self

    @model_validator(mode="after")
    def check_transcription_is_encrypted(self) -> Self:
        url = urlsplit(self.transcription_base_url)
        if url.scheme != "https" and url.hostname not in LOCAL_HOSTS:
            raise ValueError("TRANSCRIPTION_BASE_URL must use https, to protect videos")
        return self

    @field_validator("token_encryption_key")
    @classmethod
    def check_token_key(cls, value: SecretStr) -> SecretStr:
        try:
            if value.get_secret_value():
                Fernet(value.get_secret_value())
        except ValueError:
            raise ValueError("TOKEN_ENCRYPTION_KEY must be a Fernet key") from None
        return value

    @model_validator(mode="after")
    def check_callback_is_encrypted(self) -> Self:
        is_used = self.google_client_id or self.instagram_client_id
        if self.is_deployed and is_used and not self.api_public_url.startswith("https:"):
            raise ValueError("API_PUBLIC_URL must use https in staging and production")
        return self

    @model_validator(mode="after")
    def check_security(self) -> Self:
        key = self.jwt_secret_key.get_secret_value()
        if key and len(key) < MIN_JWT_SECRET_LENGTH:
            raise ValueError(
                f"JWT_SECRET_KEY must have at least {MIN_JWT_SECRET_LENGTH} characters"
            )
        if self.is_deployed and not key:
            raise ValueError("JWT_SECRET_KEY is required in staging and production")
        if "*" in self.cors_origins:
            # Requests carry a cookie, so this would let any website use it.
            raise ValueError("CORS_ORIGINS must list exact origins, not *")
        return self


@lru_cache
def get_settings() -> Settings:
    """Build the settings once and reuse them."""
    return Settings()
