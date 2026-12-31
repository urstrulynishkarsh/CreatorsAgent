"""Tests of the models and their schemas. None of them needs a database."""

import importlib
import pkgutil

import pytest
from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr
from sqlalchemy import DateTime, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers

import app.schemas
from app import models
from app.config import Settings
from app.db import types
from app.db.base import Base
from app.db.types import EncryptedSecret
from app.models.enums import ContentType, Platform
from app.schemas.base import RecordSchema

TOKEN = "ya29.secret-oauth-token"
TABLES = Base.metadata.tables


def record_schemas() -> dict[str, type[RecordSchema]]:
    for module in pkgutil.iter_modules(app.schemas.__path__):
        importlib.import_module(f"app.schemas.{module.name}")
    return {schema.__name__: schema for schema in RecordSchema.__subclasses__()}


@pytest.fixture
def use_key(monkeypatch: pytest.MonkeyPatch):
    def use(key: str) -> None:
        settings = Settings(token_encryption_key=SecretStr(key))
        monkeypatch.setattr(types, "get_settings", lambda: settings)

    return use


def test_all_models_are_registered_and_relationships_are_valid() -> None:
    configure_mappers()  # Raises when two sides of a relationship disagree.

    assert set(TABLES) == {
        getattr(models, name).__tablename__ for name in models.__all__
    }
    assert len(TABLES) == 17


def test_relationships_link_both_sides() -> None:
    user = models.User(email="creator@example.com")
    profile = models.CreatorProfile(user=user, name="Creator")
    campaign = models.Campaign(creator_profile=profile, name="Launch")
    item = models.ContentItem(
        creator_profile=profile,
        campaign=campaign,
        platform=Platform.YOUTUBE,
        content_type=ContentType.VIDEO,
    )
    parent = models.AgentRun(creator_profile=profile, agent_name="planner")
    child = models.AgentRun(
        creator_profile=profile, agent_name="writer", parent_run=parent
    )

    assert user.creator_profile is profile
    assert profile.content_items == campaign.content_items == [item]
    assert parent.child_runs == [child]


def test_every_foreign_key_is_indexed_and_says_what_deletion_does() -> None:
    for table in TABLES.values():
        # PostgreSQL can use an index for its first column alone.
        indexed = {next(iter(index.columns)).name for index in table.indexes} | {
            next(iter(constraint.columns)).name
            for constraint in table.constraints
            if isinstance(constraint, UniqueConstraint)
        }
        for key in table.foreign_keys:
            assert key.ondelete in {"CASCADE", "SET NULL"}, key
            assert key.parent.name in indexed, f"{table.name}.{key.parent.name}"


def test_every_table_records_creation_and_all_times_have_a_time_zone() -> None:
    for table in TABLES.values():
        assert table.c.created_at.server_default is not None
        for column in table.c:
            if isinstance(column.type, DateTime):
                assert column.type.timezone, f"{table.name}.{column.name}"


def test_tokens_are_encrypted_and_can_be_read_back(use_key) -> None:
    use_key(Fernet.generate_key().decode())
    column, dialect = EncryptedSecret(), postgresql.dialect()

    stored = column.process_bind_param(SecretStr(TOKEN), dialect)
    restored = column.process_result_value(stored, dialect)

    assert TOKEN not in stored
    assert restored.get_secret_value() == TOKEN
    assert TOKEN not in repr(restored)

    use_key(Fernet.generate_key().decode())
    with pytest.raises(InvalidToken):
        column.process_result_value(stored, dialect)


def test_tokens_are_refused_without_a_key_or_as_plain_text(use_key) -> None:
    column, dialect = EncryptedSecret(), postgresql.dialect()

    use_key("")
    with pytest.raises(RuntimeError, match="TOKEN_ENCRYPTION_KEY"):
        column.process_bind_param(SecretStr(TOKEN), dialect)
    with pytest.raises(TypeError) as error:
        column.process_bind_param(TOKEN, dialect)
    assert TOKEN not in str(error.value)


def test_every_model_has_a_schema_that_matches_and_hides_secrets() -> None:
    schemas = record_schemas()
    public = set(models.__all__) - {"AuthSession", "RefreshToken"}

    assert set(schemas) == {f"{name}Read" for name in public}
    for name in public:
        columns = TABLES[getattr(models, name).__tablename__].c
        hidden = set(columns.keys()) - set(schemas[f"{name}Read"].model_fields)
        expected = {
            "User": {"password_hash"},
            "SocialAccount": {"access_token", "refresh_token"},
            "CreatorMemory": {"embedding", "embedding_model"},
            "AgentRun": {"lease_token", "lease_expires_at"},
        }.get(name, set())
        assert hidden == expected, name
        assert set(schemas[f"{name}Read"].model_fields) <= set(columns.keys())
