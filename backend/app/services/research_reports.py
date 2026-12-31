"""What agents found in public sources, and in the creator's own numbers.

YouTube does not allow storing its public data for more than 30 days, and its policies
make no exception for links. So that data is kept only in ResearchReport.sources, where
it can be removed. Never copy it to the state
or the output of a workflow, or to a recorded prompt: refer to a source by its label.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import defer

from app.models import AgentRun, ResearchReport
from app.models.enums import ReportType, RunStatus
from app.services.agent_runs import LeaseLostError

logger = logging.getLogger(__name__)

CLEANUP_SECONDS = 10 * 60.0
REPORTS_PER_CLEANUP = 100

# What is left of an expired source: our own label, and when it was read.
KEPT_FIELDS = ("label", "provider", "kind", "retrieved_at")
HAS_YOUTUBE_DATA = '$[*] ? (@.provider == "youtube" && !exists(@.expired))'


async def save_report(
    session: AsyncSession, run_id: UUID, report: ResearchReport
) -> None:
    """Save the report of a running attempt, or replace the one with the same id."""
    if not await lock_attempt(session, run_id):
        raise LeaseLostError
    await session.merge(report)
    await session.commit()


async def lock_attempt(session: AsyncSession, run_id: UUID) -> bool:
    """Return whether the attempt may still write, until the end of the transaction.

    When another worker takes over a workflow, it cancels the attempts of the lost one.
    Locking the attempt makes sure that this has not happened.
    """
    running = await session.scalar(
        select(AgentRun.id)
        .where(AgentRun.id == run_id, AgentRun.status == RunStatus.RUNNING)
        .with_for_update()
    )
    return running is not None


async def get_report(
    session: AsyncSession,
    profile_id: UUID,
    report_id: UUID,
    report_type: ReportType | None = None,
) -> ResearchReport | None:
    """Return None also for a report of another creator, or of another type."""
    query = select(ResearchReport).where(
        ResearchReport.id == report_id,
        ResearchReport.creator_profile_id == profile_id,
    )
    if report_type is not None:
        query = query.where(ResearchReport.report_type == report_type)
    return await session.scalar(query)


async def list_latest(
    session: AsyncSession,
    profile_id: UUID,
    report_type: ReportType,
    *,
    limit: int,
    max_age_days: int | None = None,
) -> list[tuple[ResearchReport, AgentRun]]:
    """Return finished reports with the runs that wrote them, most recent first."""
    query = (
        select(ResearchReport, AgentRun)
        .join(AgentRun, AgentRun.id == ResearchReport.agent_run_id)
        .where(
            ResearchReport.creator_profile_id == profile_id,
            ResearchReport.report_type == report_type,
            # The report is saved a moment before its attempt ends.
            AgentRun.status == RunStatus.SUCCEEDED,
        )
        .options(defer(AgentRun.prompt))  # Large, and nobody needs it.
        .order_by(ResearchReport.created_at.desc(), ResearchReport.id)
        .limit(limit)
    )
    if max_age_days is not None:
        oldest = func.now() - timedelta(days=max_age_days)
        query = query.where(ResearchReport.created_at > oldest)
    return [(report, run) for report, run in await session.execute(query)]


def visible_sources(report: ResearchReport, max_age_days: int) -> list[dict[str, Any]]:
    """Return the sources without expired data, also if it was not removed yet."""
    if report.created_at > datetime.now(UTC) - timedelta(days=max_age_days):
        return report.sources
    return _without_youtube_data(report.sources)


async def remove_expired_sources(session: AsyncSession, max_age_days: int) -> int:
    """Remove old data of YouTube. Returns the number of changed reports."""
    reports = await session.scalars(
        select(ResearchReport)
        .where(
            ResearchReport.created_at < func.now() - timedelta(days=max_age_days),
            func.jsonb_path_exists(
                ResearchReport.sources, cast(HAS_YOUTUBE_DATA, JSONPATH)
            ),
        )
        .limit(REPORTS_PER_CLEANUP)
        # Other workers do this as well.
        .with_for_update(skip_locked=True)
    )
    changed = 0
    for report in reports:
        report.sources = _without_youtube_data(report.sources)
        changed += 1
    await session.commit()
    return changed


def _without_youtube_data(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        without_data(source) if source.get("provider") == "youtube" else source
        for source in sources
    ]


def without_data(source: dict[str, Any]) -> dict[str, Any]:
    return {key: source[key] for key in KEPT_FIELDS if key in source} | {"expired": True}


async def remove_expired_regularly(
    session_factory: async_sessionmaker[AsyncSession], max_age_days: int
) -> None:
    """Runs until it is cancelled. Several workers can do this at once.

    Waits first, because the application must start without a database.
    """
    while True:
        await asyncio.sleep(CLEANUP_SECONDS)
        try:
            changed = REPORTS_PER_CLEANUP
            while changed == REPORTS_PER_CLEANUP:
                async with session_factory() as session:
                    changed = await remove_expired_sources(session, max_age_days)
                if changed:
                    logger.info("Expired sources removed", extra={"reports": changed})
        except Exception as error:  # The next time may work.
            logger.error(
                "Expired sources were not removed", extra={"error": type(error).__name__}
            )
