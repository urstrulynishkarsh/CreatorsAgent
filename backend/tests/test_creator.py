"""Creator profiles and memories without a database: access and validation."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from app.config import Settings, get_settings
from app.dependencies import get_session
from app.main import app
from app.schemas.creator_input import (
    MAX_DETAILS_LENGTH,
    CreatorMemoryCreate,
    CreatorMemoryUpdate,
    CreatorProfileWrite,
)

URL = "/api/v1/creator"
MEMORY_URL = f"{URL}/memories/{uuid.uuid4()}"


@pytest.fixture
def guest() -> Iterator[TestClient]:
    settings = Settings(app_env="test", jwt_secret_key=SecretStr("k" * 32))
    app.dependency_overrides |= {
        get_settings: lambda: settings,
        get_session: lambda: None,
    }
    yield TestClient(app)
    app.dependency_overrides.clear()


def nested(levels: int) -> dict[str, object]:
    value: dict[str, object] = {}
    for _ in range(levels):
        value = {"a": value}
    return value


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("POST", f"{URL}/profile"),
        ("GET", f"{URL}/profile"),
        ("PUT", f"{URL}/profile"),
        ("DELETE", f"{URL}/profile"),
        ("POST", f"{URL}/memories"),
        ("GET", f"{URL}/memories"),
        ("GET", MEMORY_URL),
        ("PATCH", MEMORY_URL),
        ("DELETE", MEMORY_URL),
    ],
)
def test_every_endpoint_requires_login(
    guest: TestClient, method: str, url: str
) -> None:
    for headers in ({}, {"Authorization": "Bearer invalid"}):
        response = guest.request(method, url, headers=headers)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "unauthorized"


def test_no_creator_endpoint_is_missing_from_the_login_test() -> None:
    paths = app.openapi()["paths"]
    operations = [
        operation
        for path, methods in paths.items()
        if path.startswith(URL)
        for operation in methods.values()
    ]
    assert len(operations) == 9
    assert all(operation["security"] for operation in operations)


def test_only_the_name_is_required_and_input_is_cleaned() -> None:
    profile = CreatorProfileWrite(
        name="  Nia ",
        primary_platforms=["youtube", "youtube"],
        topics_to_avoid=["politics", " politics "],
        competitors=["@other.cook", "https://www.youtube.com/@third"],
    )

    assert profile.name == "Nia"
    assert profile.primary_platforms == ["youtube"]
    assert profile.topics_to_avoid == ["politics"]
    assert len(profile.competitors) == 2
    assert (profile.bio, profile.timezone) == (None, "UTC")


@pytest.mark.parametrize(
    "change",
    [
        {"name": None},
        {"name": "   "},
        {"name": "x" * 201},
        {"name": "two\nlines"},
        {"bio": "x" * 2_001},
        {"bio": "nul \x00"},
        {"preferred_language": "English, mostly"},
        {"timezone": "Mars/Base"},
        {"timezone": "../etc/passwd"},
        {"primary_platforms": ["myspace"]},
        {"preferred_formats": ["hologram"]},
        {"content_goals": ["goal"] * 31},
        {"topics_to_avoid": [""]},
        {"competitors": ["javascript:alert(1)"]},
        {"competitors": ["https://user:password@example.com/"]},
        {"competitors": ["https://localhost/x"]},
        {"competitors": ["https://["]},
        {"competitors": ["not a handle"]},
        {"user_id": str(uuid.uuid4())},
    ],
    ids=str,
)
def test_invalid_profiles_are_refused(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CreatorProfileWrite.model_validate({"name": "Nia"} | change)


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "secret"},
        {"content": " "},
        {"content": "x" * 5_001},
        {"content": "nul \x00"},
        {"confidence": 1.01},
        {"confidence": -0.01},
        {"confidence": float("nan")},
        {"details": None},
        {"details": ["a list"]},
        {"details": {"a": float("inf")}},
        {"details": {"a": ["nul \x00"]}},
        {"details": {"nul \x00": 1}},
        {"details": {"a": "\ud800"}},
        {"details": {"a": "x" * MAX_DETAILS_LENGTH}},
        {"details": nested(6)},
        {"details": nested(5_000)},
        {"source": "agent"},
        {"creator_profile_id": str(uuid.uuid4())},
        {"embedding": [0.0]},
    ],
    ids=lambda change: str(change)[:40] if "details" not in change else None,
)
def test_invalid_memories_are_refused(change: dict[str, object]) -> None:
    valid = {"kind": "general", "content": "Lives in Pune"}
    CreatorMemoryCreate.model_validate(valid | {"details": nested(5)})
    with pytest.raises(ValidationError):
        CreatorMemoryCreate.model_validate(valid | change)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"content": None},
        {"kind": None},
        {"status": None},
        {"status": "deleted"},
        {"details": None},
        {"source": "agent"},
    ],
    ids=str,
)
def test_invalid_memory_changes_are_refused(body: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CreatorMemoryUpdate.model_validate(body)


def test_a_change_contains_only_the_given_fields() -> None:
    change = CreatorMemoryUpdate.model_validate({"confidence": None})
    assert change.model_dump(exclude_unset=True) == {"confidence": None}
