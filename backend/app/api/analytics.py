"""The analytics reports of the current user.

A report is started as a workflow: see app/api/workflows.py.
"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, status

from app.analytics.analysis import CALCULATIONS, COMMON_CALCULATIONS, METRICS
from app.api.creator import CurrentProfileDep
from app.dependencies import SessionDep, SettingsDep
from app.errors import error_docs
from app.models.enums import Platform, ReportType
from app.schemas.analytics import AnalyticsReport
from app.services import research_reports

router = APIRouter(
    prefix="/analytics", tags=["analytics"], responses=error_docs(401, 404, 422, 503)
)


@router.get("/reports/{report_id}", summary="One analytics report with its data")
async def read_report(
    report_id: UUID,
    profile: CurrentProfileDep,
    session: SessionDep,
    settings: SettingsDep,
) -> AnalyticsReport:
    """The text refers to `data` by its `label`. YouTube's data is removed from a report
    after some weeks, and all data of an account when it is disconnected. Start a new
    analysis to see it again."""
    report = await research_reports.get_report(
        session, profile.id, report_id, ReportType.ANALYTICS
    )
    if report is None:
        # Also the answer for another creator's report, so as not to reveal it.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found.")
    data = research_reports.visible_sources(report, settings.youtube_retention_days)
    platforms = [p for p in Platform if any(item["provider"] == p for item in data)]
    return AnalyticsReport(
        id=report.id,
        agent_run_id=report.agent_run_id,
        title=report.title,
        content=report.content,
        data=data,
        metrics={platform: METRICS[platform] for platform in platforms},
        calculations={
            platform: CALCULATIONS[platform] | COMMON_CALCULATIONS
            for platform in platforms
        },
        created_at=report.created_at,
        updated_at=report.updated_at,
    )
