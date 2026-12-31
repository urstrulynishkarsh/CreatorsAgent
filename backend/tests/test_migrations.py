"""Tests of the migrations, using the SQL that Alembic prints instead of running it."""

import re
from io import StringIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.db.base import Base
from app.db.init import ALEMBIC_INI

SCRIPTS = ScriptDirectory.from_config(Config(ALEMBIC_INI))


def sql_for(action: str) -> str:
    output = StringIO()
    config = Config(ALEMBIC_INI, output_buffer=output)
    if action == "upgrade":
        command.upgrade(config, "head", sql=True)
    else:
        command.downgrade(config, "head:base", sql=True)
    return output.getvalue()


def test_history_has_one_start_and_one_end() -> None:
    assert len(SCRIPTS.get_bases()) == 1
    assert len(SCRIPTS.get_heads()) == 1


def test_upgrade_creates_the_extension_first_and_then_every_table() -> None:
    sql = sql_for("upgrade")
    created = set(re.findall(r"CREATE TABLE (\w+)", sql))

    assert created == set(Base.metadata.tables) | {"alembic_version"}
    extension = sql.index("CREATE EXTENSION IF NOT EXISTS vector")
    assert extension < sql.index("CREATE TABLE users")
    # Replacing a constraint is fine, but an upgrade must not delete data.
    assert not re.search(r"DROP (?!CONSTRAINT)|DELETE FROM|TRUNCATE", sql)


def test_downgrade_removes_the_tables_but_not_the_extension() -> None:
    sql = sql_for("downgrade")

    dropped = set(re.findall(r"DROP TABLE (\w+)", sql))
    assert dropped - {"alembic_version"} == set(Base.metadata.tables)
    assert "DROP EXTENSION" not in sql


@pytest.mark.parametrize(
    "path", [Path(script.path) for script in SCRIPTS.walk_revisions()], ids=lambda path: path.stem
)
def test_migrations_do_not_depend_on_application_code(path: Path) -> None:
    """Otherwise changing a model would change what an old migration does."""
    assert not re.search(r"^\s*(from|import) app\b", path.read_text(), re.MULTILINE)
