"""The reports that agents wrote for the current user.

A report is started as a workflow: see app/api/workflows.py.
"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, status

from app.api.creator import CurrentProfileDep
from app.dependencies import SessionDep, SettingsDep
from app.errors import error_docs
from app.schemas.agents import ResearchReportRead
from app.services import research_reports

router = APIRouter(
    prefix="/research", tags=["research"], responses=error_docs(401, 404, 422, 503)
)


@router.get("/reports/{report_id}", summary="One research report with its sources")
async def read_report(
    report_id: UUID,
    profile: CurrentProfileDep,
    session: SessionDep,
    settings: SettingsDep,
) -> ResearchReportRead:
    """The text refers to `sources` by their `label`. `statistics` are the counts as
    they were at `retrieved_at`. YouTube does not allow keeping its data, so after some
    weeks, its sources have only `"expired": true` instead."""
    report = await research_reports.get_report(session, profile.id, report_id)
    if report is None:
        # Also the answer for another creator's report, so as not to reveal it.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found.")
    sources = research_reports.visible_sources(report, settings.youtube_retention_days)
    return ResearchReportRead.model_validate(report).model_copy(
        update={"sources": sources}
    )
