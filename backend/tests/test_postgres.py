"""Tests against a real PostgreSQL server. Skipped unless RUN_POSTGRES_TESTS=1.

They use the server from the POSTGRES_ settings, but never its existing databases:
each run creates a database with a random name and drops only that one.
"""

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import models
from app.config import Settings
from app.db.init import ALEMBIC_INI, initialize_database
from app.models.agents import EMBEDDING_DIMENSIONS
from app.models.enums import (
    ActorType,
    ContentStatus,
    ContentType,
    MemoryKind,
    MemorySource,
    MemoryStatus,
    Platform,
    ReportType,
    UserRole,
)
from app.schemas.creators import SocialAccountRead
from app.services.infrastructure import Infrastructure
from tests.postgres import needs_postgres, run

pytestmark = needs_postgres


def new_profile() -> models.CreatorProfile:
    user = models.User(email=f"{uuid.uuid4().hex}@example.com")
    return models.CreatorProfile(user=user, name="Creator")


def new_item(profile: models.CreatorProfile, **values: object) -> models.ContentItem:
    return models.ContentItem(
        creator_profile=profile,
        platform=Platform.YOUTUBE,
        content_type=ContentType.VIDEO,
        **values,
    )


async def count(session: AsyncSession, model: type) -> int:
    return await session.scalar(select(func.count()).select_from(model))


def test_migrations_match_models_and_can_be_reversed(database: Settings) -> None:
    config = Config(ALEMBIC_INI)
    command.check(config)  # Raises when a model change has no migration.
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    initialize_database(database)  # Repeating it is harmless.


def test_adding_authentication_keeps_existing_users(database: Settings) -> None:
    config = Config(ALEMBIC_INI)
    user_id = uuid.uuid4()
    command.downgrade(config, "429bb4419984")

    async def add_old_user(session: AsyncSession) -> None:
        await session.execute(
            text("INSERT INTO users (id, email) VALUES (:id, 'old@example.com')"),
            {"id": user_id},
        )
        await session.commit()

    async def check_user(session: AsyncSession) -> None:
        user = await session.get(models.User, user_id)
        assert (user.email, user.role) == ("old@example.com", UserRole.CREATOR)
        assert user.password_hash is None
        with pytest.raises(IntegrityError, match="ck_users_role"):
            await session.execute(text("UPDATE users SET role = 'owner'"))

    run(database, add_old_user)
    command.upgrade(config, "head")
    run(database, check_user)


def test_extending_memories_keeps_existing_rows(database: Settings) -> None:
    config = Config(ALEMBIC_INI)
    ids = {"user": uuid.uuid4(), "profile": uuid.uuid4(), "memory": uuid.uuid4()}
    command.downgrade(config, "293475ebddb8")

    async def add_old_rows(session: AsyncSession) -> None:
        for statement in (
            "INSERT INTO users (id, email) VALUES (:user, 'before@example.com')",
            "INSERT INTO creator_profiles (id, user_id, name, niche)"
            " VALUES (:profile, :user, 'Before', 'cooking')",
            "INSERT INTO creator_memories"
            " (id, creator_profile_id, kind, source, content)"
            " VALUES (:memory, :profile, 'past_content', 'agent', 'Old text')",
        ):
            await session.execute(text(statement), ids)
        await session.commit()

    async def check_rows(session: AsyncSession) -> None:
        profile = await session.get(models.CreatorProfile, ids["profile"])
        assert (profile.name, profile.niche) == ("Before", "cooking")
        assert profile.competitors == profile.primary_platforms == []
        memory = await session.get(models.CreatorMemory, ids["memory"])
        assert (memory.kind, memory.content) == (MemoryKind.PAST_CONTENT, "Old text")
        assert (memory.status, memory.confidence, memory.details) == (
            MemoryStatus.ACTIVE,
            None,
            {},
        )
        memory.kind = MemoryKind.CORRECTION
        await session.commit()

    async def check_kind_and_restore(session: AsyncSession) -> None:
        memory = await session.get(models.CreatorMemory, ids["memory"])
        assert memory.kind == MemoryKind.CORRECTION
        await session.delete(await session.get(models.User, ids["user"]))
        await session.commit()

    run(database, add_old_rows)
    command.upgrade(config, "head")
    run(database, check_rows)
    # Going back would lose the meaning of the new kind, so it refuses.
    with pytest.raises(IntegrityError, match="ck_creator_memories_kind"):
        command.downgrade(config, "293475ebddb8")
    run(database, check_kind_and_restore)


def test_adding_strategies_keeps_reports_and_cannot_be_undone_with_some(
    database: Settings,
) -> None:
    config = Config(ALEMBIC_INI)
    before = "c4e8a1f2b735"
    ids = {name: uuid.uuid4() for name in ("user", "profile", "old", "new")}

    def insert(name: str, report_type: str) -> str:
        return (
            "INSERT INTO research_reports"
            " (id, creator_profile_id, report_type, title, content)"
            f" VALUES (:{name}, :profile, '{report_type}', 'x', 'x')"
        )

    async def add_old(session: AsyncSession) -> None:
        for statement in (
            "INSERT INTO users (id, email) VALUES (:user, 'reports@example.com')",
            "INSERT INTO creator_profiles (id, user_id, name) VALUES (:profile, :user, 'x')",
            insert("old", "analytics"),
        ):
            await session.execute(text(statement), ids)
        await session.commit()
        with pytest.raises(IntegrityError, match="ck_research_reports_report_type"):
            await session.execute(text(insert("new", "strategy")), ids)

    async def add_new(session: AsyncSession) -> None:
        report = await session.get(models.ResearchReport, ids["old"])
        assert report.report_type == ReportType.ANALYTICS
        await session.execute(text(insert("new", "strategy")), ids)
        await session.commit()

    async def remove(session: AsyncSession) -> None:
        await session.delete(await session.get(models.User, ids["user"]))
        await session.commit()

    command.downgrade(config, before)
    run(database, add_old)
    command.upgrade(config, "head")
    run(database, add_new)
    with pytest.raises(IntegrityError, match="ck_research_reports_report_type"):
        command.downgrade(config, before)
    run(database, remove)


@pytest.mark.parametrize(
    ("constraint", "change"),
    [
        ("ck_creator_memories_kind", "kind = 'other'"),
        ("ck_creator_memories_status", "status = 'hidden'"),
        ("ck_creator_memories_confidence_in_range", "confidence = 1.5"),
    ],
)
def test_memory_columns_refuse_other_values(
    database: Settings, constraint: str, change: str
) -> None:
    async def work(session: AsyncSession) -> None:
        # Every value the models allow must also be allowed by the migration.
        profile = new_profile()
        session.add_all(
            models.CreatorMemory(
                creator_profile=profile,
                kind=kind,
                source=MemorySource.CREATOR,
                content="Text",
            )
            for kind in MemoryKind
        )
        await session.flush()
        with pytest.raises(IntegrityError, match=constraint):
            await session.execute(text(f"UPDATE creator_memories SET {change}"))

    run(database, work)


def test_postgres_is_reported_as_up(database: Settings) -> None:
    async def check() -> bool:
        infrastructure = Infrastructure(database)
        try:
            return (await infrastructure.check()).postgres
        finally:
            await infrastructure.close()

    assert asyncio.run(check())


def test_tokens_are_unreadable_in_the_table(database: Settings) -> None:
    async def work(session: AsyncSession) -> None:
        account = models.SocialAccount(
            creator_profile=new_profile(),
            platform=Platform.INSTAGRAM,
            platform_account_id="123",
            access_token=SecretStr("plain-token"),
        )
        session.add(account)
        await session.commit()

        stored = await session.scalar(text("SELECT access_token FROM social_accounts"))
        assert "plain-token" not in stored
        await session.refresh(account)
        assert account.access_token.get_secret_value() == "plain-token"
        response = SocialAccountRead.model_validate(account).model_dump_json()
        assert "token\"" not in response and "plain-token" not in response

    run(database, work)


def test_updated_at_changes_and_is_readable_after_an_update(database: Settings) -> None:
    async def work(session: AsyncSession) -> None:
        profile = new_profile()
        session.add(profile)
        await session.commit()
        before = profile.updated_at
        profile.niche = "cooking"
        await session.commit()
        assert profile.updated_at > before

    run(database, work)


def test_uncommitted_work_is_rolled_back(database: Settings) -> None:
    email = f"{uuid.uuid4().hex}@example.com"
    query = select(models.User).where(models.User.email == email)

    async def add_without_commit(session: AsyncSession) -> None:
        session.add(models.User(email=email))
        await session.flush()

    async def confirm_absent(session: AsyncSession) -> None:
        assert await session.scalar(query) is None

    run(database, add_without_commit)
    run(database, confirm_absent)


def test_invalid_rows_are_rejected(database: Settings) -> None:
    now = datetime.now(UTC)

    def duplicate_email() -> list[object]:
        email = f"{uuid.uuid4().hex}@example.com"
        return [models.User(email=email), models.User(email=email.upper())]

    def two_pending_approvals() -> list[object]:
        item = new_item(new_profile())
        return [models.Approval(content_item=item), models.Approval(content_item=item)]

    cases: dict[str, Callable[[], list[object]]] = {
        "uq_users_email_lower": duplicate_email,
        "uq_approvals_one_pending_per_item": two_pending_approvals,
        "ck_content_items_published_has_time": lambda: [
            new_item(new_profile(), status=ContentStatus.PUBLISHED)
        ],
        "ck_content_metrics_not_negative": lambda: [
            models.ContentMetric(
                content_item=new_item(new_profile()), captured_at=now, views=-1
            )
        ],
        "ck_agent_runs_times_in_order": lambda: [
            models.AgentRun(
                creator_profile=new_profile(),
                agent_name="writer",
                started_at=now,
                finished_at=now - timedelta(seconds=1),
            )
        ],
        "ck_creator_memories_embedding_has_model": lambda: [
            models.CreatorMemory(
                creator_profile=new_profile(),
                kind=MemoryKind.STYLE,
                source=MemorySource.CREATOR,
                content="Short sentences",
                embedding=[0.0] * EMBEDDING_DIMENSIONS,
            )
        ],
    }

    async def work(session: AsyncSession) -> None:
        for constraint, build in cases.items():
            session.add_all(build())
            with pytest.raises(IntegrityError, match=constraint):
                await session.flush()
            await session.rollback()

    run(database, work)


def test_deleting_a_user_removes_their_data_but_keeps_the_audit_log(
    database: Settings,
) -> None:
    async def work(session: AsyncSession) -> None:
        profile = new_profile()
        item = new_item(profile)
        run_record = models.AgentRun(creator_profile=profile, agent_name="writer")
        audit = models.AuditLog(
            actor_type=ActorType.USER, user=profile.user, action="content_item.created"
        )
        session.add_all(
            [
                models.ContentMetric(content_item=item, captured_at=datetime.now(UTC)),
                models.AgentEvent(agent_run=run_record, sequence=1, event_type="start"),
                models.CreatorMemory(
                    creator_profile=profile,
                    source_run=run_record,
                    kind=MemoryKind.STYLE,
                    source=MemorySource.AGENT,
                    content="Short sentences",
                ),
                audit,
            ]
        )
        await session.commit()
        user_id, item_id = profile.user_id, item.id
        session.expunge_all()

        loaded = await session.scalar(
            select(models.ContentItem)
            .where(models.ContentItem.id == item_id)
            .options(selectinload(models.ContentItem.metrics))
        )
        assert len(loaded.metrics) == 1
        session.expunge_all()

        await session.delete(await session.get(models.User, user_id))
        await session.commit()

        assert await session.get(models.ContentItem, item_id) is None
        for model in (models.AgentEvent, models.CreatorMemory, models.ContentMetric):
            assert await count(session, model) == 0
        kept = await session.get(models.AuditLog, audit.id)
        assert kept is not None and kept.user_id is None

    run(database, work)
