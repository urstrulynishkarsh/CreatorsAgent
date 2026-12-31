"""The strategies of a creator, and the evidence that they refer to.

A strategy is stored like other reports: its text and references in research_reports,
and its structured form as the output of the run that wrote it.

Every function takes the id of the current user's profile, and finds nothing of others.
"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Row, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AgentRun, ResearchReport
from app.models.enums import ReportType, RunStatus
from app.services import content_metrics
from app.services.research_reports import visible_sources


def _strategies_of(profile_id: UUID, *columns: Any) -> Select[Any]:
    return (
        select(*columns)
        .select_from(ResearchReport)
        .join(AgentRun, AgentRun.id == ResearchReport.agent_run_id)
        .where(
            ResearchReport.creator_profile_id == profile_id,
            ResearchReport.report_type == ReportType.STRATEGY,
            # The report is saved a moment before its attempt ends.
            AgentRun.status == RunStatus.SUCCEEDED,
        )
    )


async def list_strategies(
    session: AsyncSession, profile_id: UUID, *, limit: int, offset: int
) -> tuple[Sequence[Row[Any]], int]:
    """Return one page without the texts, most recent first, and the number of all."""
    total = await session.scalar(_strategies_of(profile_id, func.count()))
    page = await session.execute(
        _strategies_of(
            profile_id,
            ResearchReport.id,
            ResearchReport.title,
            ResearchReport.created_at,
            AgentRun.parent_run_id.label("workflow_id"),
            AgentRun.agent_name,
            AgentRun.output["calendar_start"].astext.label("calendar_start"),
            AgentRun.output["calendar_end"].astext.label("calendar_end"),
        )
        # The id keeps the order stable between reports of the same moment.
        .order_by(ResearchReport.created_at.desc(), ResearchReport.id)
        .limit(limit)
        .offset(offset)
    )
    return page.all(), total


async def get_strategy(
    session: AsyncSession, profile_id: UUID, report_id: UUID
) -> tuple[ResearchReport, AgentRun] | None:
    """Return None also for a report of another creator, or of another type."""
    row = (
        await session.execute(
            _strategies_of(profile_id, ResearchReport, AgentRun).where(
                ResearchReport.id == report_id
            )
        )
    ).one_or_none()
    return None if row is None else (row[0], row[1])


async def find_evidence(
    session: AsyncSession,
    profile_id: UUID,
    references: list[dict[str, Any]],
    max_age_days: int,
) -> list[dict[str, Any]]:
    """Add to each reference what it refers to, as far as that still exists.

    It is read from where it is kept, so nothing is shown that was deleted there, or
    that may not be shown any longer.
    """
    report_ids = {UUID(item["report_id"]) for item in references if "report_id" in item}
    sources: dict[tuple[str, str], dict[str, Any]] = {}
    if report_ids:
        reports = await session.scalars(
            select(ResearchReport).where(
                ResearchReport.id.in_(report_ids),
                ResearchReport.creator_profile_id == profile_id,
            )
        )
        for report in reports:
            for source in visible_sources(report, max_age_days):
                # Labels of that report, which mean something else here.
                shown = {k: v for k, v in source.items() if k != "based_on"}
                sources[str(report.id), source["label"]] = shown
    measurements = await content_metrics.find_measurements(
        session, profile_id, {i["metric_id"] for i in references if "metric_id" in i}
    )

    def find(item: dict[str, Any]) -> list[dict[str, Any]]:
        if "metric_id" in item:
            found = measurements.get(item["metric_id"])
            if found is None:
                return [{"expired": True}]
            point = content_metrics.as_data_point(*found)
            return [
                {"provider": point.platform.value}
                | point.model_dump(
                    mode="json", exclude={"platform", "based_on"}, exclude_none=True
                )
            ]
        labels = item.get("source_labels") or [item.get("source_label")]
        return [
            sources.get((item["report_id"], label), {"label": label, "expired": True})
            for label in labels
        ]

    return [
        item | {"data": find(item) if "report_id" in item or "metric_id" in item else []}
        for item in references
    ]
