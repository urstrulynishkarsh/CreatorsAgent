"""Stores what connected accounts reported about their content."""

from collections.abc import Collection
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select, true
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.analytics.analysis import Earlier
from app.analytics.exceptions import AccountDisconnectedError
from app.analytics.schemas import DataPoint, Metrics, Performance
from app.models import ContentItem, ContentMetric, ResearchReport, SocialAccount
from app.models.enums import AccountStatus, ContentStatus, ContentType, Platform
from app.services.agent_runs import LeaseLostError
from app.services.research_reports import lock_attempt, save_report

COLUMNS = ("views", "likes", "comments", "shares", "saves")
# A measurement that is not even a day older shows nothing new.
MIN_DISTANCE = timedelta(days=1)


async def save_performance(
    session: AsyncSession,
    run_id: UUID,
    profile_id: UUID,
    account_id: UUID,
    performance: Performance,
) -> dict[str, Earlier]:
    """Save the content and its totals, without duplicates.

    Returns the last older measurement of each, by the platform's id of the content.
    """
    await _lock_accounts(session, {account_id})
    if not await lock_attempt(session, run_id):
        raise LeaseLostError
    items = await _save_items(session, profile_id, account_id, performance)
    earlier = await _find_earlier(session, items, performance)
    await _save_metrics(session, items, performance)
    await session.commit()
    return earlier


async def save_analytics_report(
    session: AsyncSession,
    run_id: UUID,
    account_ids: Collection[UUID],
    report: ResearchReport,
) -> None:
    """Refuse to save data of an account that was disconnected in the meantime."""
    await _lock_accounts(session, account_ids)
    await save_report(session, run_id, report)


async def list_latest_totals(
    session: AsyncSession, profile_id: UUID, account_ids: Collection[UUID], *, limit: int
) -> list[tuple[ContentItem, ContentMetric]]:
    """Return the newest content of these accounts with its last measurement."""
    latest = (
        select(ContentMetric)
        .where(ContentMetric.content_item_id == ContentItem.id)
        .order_by(ContentMetric.captured_at.desc())
        .limit(1)
        .lateral()
    )
    metric = aliased(ContentMetric, latest)
    rows = await session.execute(
        select(ContentItem, metric)
        .join(latest, true())
        .where(
            ContentItem.creator_profile_id == profile_id,
            ContentItem.social_account_id.in_(account_ids),
            ContentItem.platform_content_id.is_not(None),
            ContentItem.published_at.is_not(None),
        )
        .order_by(ContentItem.published_at.desc(), ContentItem.id)
        .limit(limit)
    )
    return [(item, found) for item, found in rows]


async def find_measurements(
    session: AsyncSession, profile_id: UUID, metric_ids: Collection[int]
) -> dict[int, tuple[ContentItem, ContentMetric]]:
    """Return those that still exist and belong to this creator, by their id."""
    if not metric_ids:
        return {}
    rows = await session.execute(
        select(ContentItem, ContentMetric)
        .join(ContentMetric, ContentMetric.content_item_id == ContentItem.id)
        .where(
            ContentMetric.id.in_(metric_ids),
            ContentItem.creator_profile_id == profile_id,
        )
    )
    return {metric.id: (item, metric) for item, metric in rows}


def as_data_point(item: ContentItem, metric: ContentMetric) -> DataPoint:
    """The totals of one video or post, in the form that reports have."""
    return DataPoint(
        platform=item.platform,
        account_id=item.social_account_id,
        kind="content",
        name=item.title,
        raw={
            name: value
            for name in COLUMNS
            if (value := getattr(metric, name)) is not None
        },
        raw_is_total=True,
        content_type=item.content_type,
        published_at=item.published_at,
        retrieved_at=metric.captured_at,
    )


async def _lock_accounts(session: AsyncSession, ids: Collection[UUID]) -> None:
    connected = await session.scalars(
        select(SocialAccount.id)
        .where(
            SocialAccount.id.in_(ids),
            SocialAccount.status == AccountStatus.CONNECTED,
            SocialAccount.data_consent_at.is_not(None),
        )
        .order_by(SocialAccount.id)
        # Others may read it, but disconnecting has to wait.
        .with_for_update(read=True)
    )
    if set(connected) != set(ids):
        raise AccountDisconnectedError


async def _save_items(
    session: AsyncSession, profile_id: UUID, account_id: UUID, performance: Performance
) -> dict[str, UUID]:
    if not performance.content:
        return {}
    # The most general type of the platform, if it did not say more.
    default = (
        ContentType.VIDEO
        if performance.platform == Platform.YOUTUBE
        else ContentType.POST
    )
    statement = insert(ContentItem).values(
        [
            {
                "creator_profile_id": profile_id,
                "social_account_id": account_id,
                "platform": performance.platform,
                "content_type": item.content_type or default,
                "status": ContentStatus.PUBLISHED,
                "title": item.title and item.title[:500],
                "published_at": item.published_at,
                "platform_content_id": item.platform_content_id,
            }
            for item in performance.content
        ]
    )
    new = statement.excluded
    rows = await session.execute(
        statement.on_conflict_do_update(
            constraint="uq_content_items_social_account_id_platform_content_id",
            set_={
                "title": new.title,
                "content_type": new.content_type,
                "published_at": new.published_at,
                # Also shows when the content was last seen on the platform.
                "updated_at": func.now(),
            },
        ).returning(ContentItem.platform_content_id, ContentItem.id)
    )
    return {row.platform_content_id: row.id for row in rows}


async def _find_earlier(
    session: AsyncSession, items: dict[str, UUID], performance: Performance
) -> dict[str, Earlier]:
    names = {id: platform_id for platform_id, id in items.items()}
    rows = await session.scalars(
        select(ContentMetric)
        .where(
            ContentMetric.content_item_id.in_(names),
            ContentMetric.captured_at <= performance.measured_at - MIN_DISTANCE,
        )
        .ext(distinct_on(ContentMetric.content_item_id))
        .order_by(ContentMetric.content_item_id, ContentMetric.captured_at.desc())
    )
    return {
        names[row.content_item_id]: Earlier(
            metrics={
                name: value
                for name in COLUMNS
                if (value := getattr(row, name)) is not None
            },
            days_ago=(performance.measured_at - row.captured_at) / timedelta(days=1),
        )
        for row in rows
    }


async def _save_metrics(
    session: AsyncSession, items: dict[str, UUID], performance: Performance
) -> None:
    rows = [
        {
            "content_item_id": items[item.platform_content_id],
            "captured_at": performance.measured_at,
            **_columns(item.total),
        }
        for item in performance.content
        if any(value is not None for value in _columns(item.total).values())
    ]
    if not rows:
        return
    statement = insert(ContentMetric).values(rows)
    changed = (*COLUMNS, "watch_time_seconds")
    await session.execute(
        # Platforms correct their numbers, so the later reading is the better one.
        statement.on_conflict_do_update(
            constraint="uq_content_metrics_content_item_id_captured_at",
            set_={name: getattr(statement.excluded, name) for name in changed},
        )
    )


def _columns(metrics: Metrics) -> dict[str, int | None]:
    """Reach has no column. It is only in the report."""
    minutes = metrics.get("minutes_watched")
    return {
        **{name: _whole(metrics.get(name)) for name in COLUMNS},
        "watch_time_seconds": None if minutes is None else round(minutes * 60),
    }


def _whole(value: int | float | None) -> int | None:
    return None if value is None else round(value)
