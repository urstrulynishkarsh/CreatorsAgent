"""Tests for the JSON log format."""

import json
import logging
import sys

from app.logging_config import JsonFormatter


def test_log_line_is_json_with_extra_fields_and_exception() -> None:
    try:
        raise ValueError("broken")
    except ValueError:
        record = logging.getLogger("app.test").makeRecord(
            "app.test",
            logging.ERROR,
            __file__,
            1,
            "Failed %s",
            ("task",),
            sys.exc_info(),
            extra={"path": "/x"},
        )
    line = JsonFormatter().format(record)
    entry = json.loads(line)

    assert "\n" not in line
    assert entry["level"] == "ERROR"
    assert entry["logger"] == "app.test"
    assert entry["message"] == "Failed task"
    assert entry["path"] == "/x"
    assert "ValueError: broken" in entry["exception"]
