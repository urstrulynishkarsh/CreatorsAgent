"""Content strategies of the current user.

A strategy is made by a workflow: see app/api/workflows.py for following it.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.analytics.analysis import CALCULATIONS, COMMON_CALCULATIONS, METRICS
from app.api.creator import CurrentProfileDep
from app.api.llm import UserIdDep
from app.api.workflows import MAX_BODY_BYTES, limit_starts
from app.dependencies import SessionDep, SettingsDep, WorkflowsDep
from app.errors import error_docs
from app.models.enums import Platform
from app.schemas.strategy import (
    Evidence,
    StrategyReport,
    StrategyReportPage,
    StrategyReportSummary,
    StrategyRequest,
    StrategyResult,
)
from app.schemas.workflows import WorkflowRequest, WorkflowResult
from app.services import strategy_reports

router = APIRouter(
    prefix="/strategy",
    tags=["strategy"],
    responses=error_docs(401, 404, 422, 503),
    max_body_size=MAX_BODY_BYTES,
)


@router.post(
    "/generate",
    summary="Start making a content strategy",
    status_code=status.HTTP_202_ACCEPTED,
    # Counted together with all other workflows.
    dependencies=[Depends(limit_starts)],
    responses=error_docs(413, 429),
)
async def generate(
    body: StrategyRequest, user_id: UserIdDep, workflows: WorkflowsDep
) -> WorkflowResult:
    """Returns at once. Ask `/api/v1/workflows/{workflow_id}` how it goes. When it has
    succeeded, `final_result` has the strategy, and its `report_id`. Needs a creator
    profile. Uses the research and analytics reports that exist, and starts none."""
    return await workflows.submit(
        user_id,
        WorkflowRequest(
            user_request=body.user_request,
            task_type="strategy",
            agent_name=body.agent_name,
        ),
    )


@router.get("/reports", summary="Your strategies, most recent first")
async def list_reports(
    profile: CurrentProfileDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> StrategyReportPage:
    rows, total = await strategy_reports.list_strategies(
        session, profile.id, limit=limit, offset=offset
    )
    return StrategyReportPage(
        items=[StrategyReportSummary.model_validate(dict(row._mapping)) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/reports/{report_id}", summary="One strategy with its evidence")
async def read_report(
    report_id: UUID,
    profile: CurrentProfileDep,
    session: SessionDep,
    settings: SettingsDep,
) -> StrategyReport:
    """`strategy` holds suggestions of a model, and `evidence` what they are based on, by
    `label`. The data behind a label is read from the report that it comes from, so it is
    gone when it was removed there."""
    found = await strategy_reports.get_strategy(session, profile.id, report_id)
    if found is None:
        # Also the answer for another creator's report, so as not to reveal it.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found.")
    report, run = found
    strategy = StrategyResult.model_validate(run.output)
    evidence = await strategy_reports.find_evidence(
        session, profile.id, report.sources, settings.youtube_retention_days
    )
    providers = {
        data.get("provider")
        for item in evidence
        for data in item["data"]
        if "account_id" in data
    }
    platforms = [platform for platform in Platform if platform in providers]
    return StrategyReport(
        id=report.id,
        workflow_id=run.parent_run_id,
        agent_name=run.agent_name,
        title=report.title,
        calendar_start=strategy.calendar_start,
        calendar_end=strategy.calendar_end,
        created_at=report.created_at,
        content=report.content,
        strategy=strategy,
        evidence=[Evidence.model_validate(item) for item in evidence],
        metrics={platform: METRICS[platform] for platform in platforms},
        calculations={
            platform: CALCULATIONS[platform] | COMMON_CALCULATIONS
            for platform in platforms
        },
    )
