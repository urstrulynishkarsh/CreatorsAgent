"""Structured logging: one JSON object per line."""

import json
import logging
from datetime import UTC, datetime

# Attributes every log record has. Anything else was passed through `extra`.
_STANDARD_ATTRIBUTES = set(vars(logging.makeLogRecord({}))) | {
    "message",
    "asctime",
    "color_message",  # Uvicorn's copy of the message with terminal colors.
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _STANDARD_ATTRIBUTES:
                entry[key] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


class HideCallbackSecrets(logging.Filter):
    """Removes the query of the addresses to which platforms send creators back.

    It has the code that gives access to an account, and Uvicorn logs whole addresses.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                value.partition("?")[0]
                if isinstance(value, str) and "/callback?" in value
                else value
                for value in record.args
            )
        return True


def configure_logging(level: str) -> None:
    """Send all logs, including Uvicorn's, to stderr as JSON."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)

    # At DEBUG, these write whole requests to the log, including prompts. At INFO, the
    # HTTP client writes addresses, which hold tokens for Instagram.
    for name in ("openai", "google_genai", "httpx2", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)

    logging.getLogger("uvicorn.access").addFilter(HideCallbackSecrets())

    # Uvicorn installs its own plain-text handlers before it imports the app.
    for name in ("uvicorn", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
