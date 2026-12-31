"""Reads everything that a strategy can be based on, and says what does not exist.

Each piece gets a label that suggestions can name as evidence: `p` for the profile, `t`
for findings of trend research, `d` for the creator's own numbers, and `m` for memories.

Nothing is copied to the report of the strategy: `references` says where each piece is
kept. So the rules for deleting platform data in the other reports are enough.
"""

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics.analysis import TITLES
from app.analytics.schemas import DataPoint
from app.analytics.service import AnalyticsService
from app.models import AgentRun, CreatorProfile, ResearchReport
from app.models.enums import Platform, ReportType
from app.schemas.research import TrendResearchResult
from app.schemas.strategy import Basis, UsedReport
from app.services import content_metrics, memories, research_reports, social_accounts

logger = logging.getLogger(__name__)

# Trend research looks at the last 30 days, so older reports are about the past.
MAX_RESEARCH_AGE_DAYS = 30
MAX_RESEARCH_REPORTS = 3
# Older analytics are still used, but the creator is told.
OLD_ANALYTICS_DAYS = 30
MAX_ANALYTICS_REPORTS = 10
# Content that no analytics report covers.
MAX_OLDER_CONTENT = 20
MAX_MEMORIES = 30
MAX_MEMORY_LENGTH = 500

FACTS = (
    "niche",
    "bio",
    "target_audience",
    "brand_voice",
    "preferred_language",
    "posting_frequency",
    "primary_platforms",
    "preferred_formats",
    "content_goals",
    "topics_to_avoid",
)

TREND = "trend"
COMPETITOR_PATTERN = "competitor_pattern"


@dataclass(frozen=True)
class Finding:
    """Something that trend research found, in the words of its model."""

    kind: str
    text: str
    report_id: UUID
    found_on: date
    # The labels of its sources in that report.
    sources: list[str]


@dataclass
class Inputs:
    timezone: str
    topics_to_avoid: list[str]
    # Where the creator is active. Empty if nobody knows.
    platforms: set[Platform]
    # All by label. A fact is the field of the profile and its value.
    facts: dict[str, tuple[str, Any]] = field(default_factory=dict)
    findings: dict[str, Finding] = field(default_factory=dict)
    points: dict[str, DataPoint] = field(default_factory=dict)
    memories: dict[str, tuple[UUID, str]] = field(default_factory=dict)
    # By label, where the piece is kept. Memories are referred to by id instead.
    references: dict[str, dict[str, Any]] = field(default_factory=dict)
    used_reports: list[UsedReport] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)

    @property
    def has_evidence(self) -> bool:
        return bool(self.facts or self.findings or self.points or self.memories)


async def read_inputs(
    session: AsyncSession,
    profile: CreatorProfile,
    analytics: AnalyticsService,
    *,
    uses_memories: bool,
) -> Inputs:
    """Read the same for both versions of the agent, except for the memories."""
    accounts = [
        account
        for account in await social_accounts.list_accounts(session, profile.id)
        # Without the creator's consent, their numbers are not used.
        if account.data_consent_at is not None
    ]
    inputs = Inputs(
        timezone=profile.timezone,
        topics_to_avoid=profile.topics_to_avoid,
        platforms={Platform(name) for name in profile.primary_platforms}
        | {account.platform for account in accounts},
    )
    _add_facts(inputs, profile)
    if uses_memories:
        found, _ = await memories.list_memories(session, profile.id, limit=MAX_MEMORIES)
        inputs.memories = {
            f"m{n}": (item.id, f"{item.kind}: {item.content[:MAX_MEMORY_LENGTH]}")
            for n, item in enumerate(found, start=1)
        }

    research = await research_reports.list_latest(
        session,
        profile.id,
        ReportType.TREND,
        limit=MAX_RESEARCH_REPORTS,
        max_age_days=MAX_RESEARCH_AGE_DAYS,
    )
    _add_findings(inputs, research, analytics.youtube_retention_days)

    platforms = {account.id: account.platform for account in accounts}
    if platforms:
        reports = await research_reports.list_latest(
            session, profile.id, ReportType.ANALYTICS, limit=MAX_ANALYTICS_REPORTS
        )
        _add_analytics(inputs, reports, set(platforms), analytics)
        await _add_older_content(session, inputs, profile.id, set(platforms))
    _add_missing_analytics(inputs, set(platforms.values()))
    return inputs


def _add_facts(inputs: Inputs, profile: CreatorProfile) -> None:
    for name in FACTS:
        value = getattr(profile, name)
        if value:
            label = f"p{len(inputs.facts) + 1}"
            inputs.facts[label] = (name, value)
            inputs.references[label] = {"basis": Basis.PROFILE.value, "kind": name}


def _add_findings(
    inputs: Inputs,
    reports: list[tuple[ResearchReport, AgentRun]],
    retention_days: int,
) -> None:
    has_expired = False
    for report, run in reports:
        try:
            result = TrendResearchResult.model_validate(run.output)
        except ValidationError:
            # Without the text of the exception, which quotes the report.
            logger.warning("Report could not be read", extra={"report_id": report.id})
            continue
        visible = {
            source["label"]
            for source in research_reports.visible_sources(report, retention_days)
            if not source.get("expired")
        }
        is_used = False
        for kind, text, evidence in _read_findings(result):
            sources = [label for label in evidence if label in visible]
            if not sources:
                has_expired = True
                continue
            label = f"t{len(inputs.findings) + 1}"
            inputs.findings[label] = Finding(
                kind, text, report.id, report.created_at.date(), sources
            )
            inputs.references[label] = {
                "basis": Basis.PUBLIC_RESEARCH.value,
                "kind": kind,
                "finding": text,
                "report_id": str(report.id),
                "source_labels": sources,
            }
            is_used = True
        if is_used:
            _add_report(inputs, report, run)

    if has_expired:
        inputs.limitations.append(
            "Findings of older research were left out, because their sources were"
            " removed."
        )
    kinds = {finding.kind for finding in inputs.findings.values()}
    if TREND not in kinds:
        inputs.missing.append(
            f"There are no researched trends of the last {MAX_RESEARCH_AGE_DAYS} days."
            " Run trend research to get trending topics."
        )
    if COMPETITOR_PATTERN not in kinds:
        inputs.missing.append(
            "There is no recent research about competitors. Add competitors to the"
            " profile, and run trend research."
        )


def _read_findings(result: TrendResearchResult) -> Iterator[tuple[str, str, list[str]]]:
    """Leave out the report's video ideas and keywords, which are suggestions themselves
    and no evidence."""
    if result.summary:
        yield "summary", result.summary.description, result.summary.evidence
    for trend in result.trends:
        yield TREND, f"{trend.topic}: {trend.description}", trend.evidence
    for item in result.formats:
        yield "format", f"{item.name}: {item.description}", item.evidence
    for finding in result.competitor_patterns:
        yield COMPETITOR_PATTERN, finding.description, finding.evidence
    for finding in result.audience_signals:
        yield "audience_signal", finding.description, finding.evidence


def _add_analytics(
    inputs: Inputs,
    reports: list[tuple[ResearchReport, AgentRun]],
    account_ids: set[UUID],
    analytics: AnalyticsService,
) -> None:
    """Take the data of each account from the newest report that still has some."""
    left = set(account_ids)
    too_old = datetime.now(UTC) - timedelta(days=OLD_ANALYTICS_DAYS)
    for report, run in reports:
        found: dict[str, DataPoint] = {}
        for source in research_reports.visible_sources(
            report, analytics.youtube_retention_days
        ):
            if source.get("expired"):
                continue
            point = DataPoint.model_validate(source | {"platform": source["provider"]})
            if point.account_id in left:
                found[source["label"]] = point
        if not found:
            continue
        # The labels of several reports would clash.
        first = len(inputs.points) + 1
        labels = {old: f"d{n}" for n, old in enumerate(found, start=first)}
        for old, point in found.items():
            may_calculate = analytics.may_calculate(point.platform)
            inputs.points[labels[old]] = point.model_copy(
                update={
                    "calculated": point.calculated if may_calculate else {},
                    "based_on": [labels[i] for i in point.based_on if i in labels],
                }
            )
            inputs.references[labels[old]] = {
                "basis": Basis.OWN_DATA.value,
                "kind": point.kind,
                "report_id": str(report.id),
                "source_label": old,
            }
        left -= {point.account_id for point in found.values()}
        _add_report(inputs, report, run)
        if report.created_at < too_old:
            names = {TITLES[point.platform] for point in found.values()}
            inputs.limitations.append(
                f"The newest analytics of {' and '.join(sorted(names))} are from"
                f" {report.created_at.date()}. Run analytics again for current data."
            )


async def _add_older_content(
    session: AsyncSession, inputs: Inputs, profile_id: UUID, account_ids: set[UUID]
) -> None:
    known = {
        (point.account_id, point.published_at)
        for point in inputs.points.values()
        if point.kind == "content"
    }
    # As many more as can be known already.
    rows = await content_metrics.list_latest_totals(
        session, profile_id, account_ids, limit=MAX_OLDER_CONTENT + len(known)
    )
    older = [
        (item, metric)
        for item, metric in rows
        if (item.social_account_id, item.published_at) not in known
    ]
    for item, metric in older[:MAX_OLDER_CONTENT]:
        label = f"d{len(inputs.points) + 1}"
        inputs.points[label] = content_metrics.as_data_point(item, metric)
        inputs.references[label] = {
            "basis": Basis.OWN_DATA.value,
            "kind": "content",
            "metric_id": metric.id,
        }


def _add_missing_analytics(inputs: Inputs, connected: set[Platform]) -> None:
    analyzed = {
        point.platform
        for label, point in inputs.points.items()
        if "report_id" in inputs.references[label]
    }
    stored = {point.platform for point in inputs.points.values()}
    for platform in Platform:
        if platform in analyzed or (
            inputs.platforms and platform not in inputs.platforms
        ):
            continue
        title = TITLES[platform]
        if platform not in connected:
            text = f"No {title} account is connected, so its performance is unknown."
        elif platform in stored:
            text = (
                f"There is no analytics report about {title}, so only the last stored"
                " totals of its content are used. Run analytics first."
            )
        else:
            text = (
                f"There are no analytics of {title}, so its performance is unknown. Run"
                " analytics first."
            )
        inputs.missing.append(text)


def _add_report(inputs: Inputs, report: ResearchReport, run: AgentRun) -> None:
    inputs.used_reports.append(
        UsedReport(
            report_id=report.id,
            report_type=report.report_type,
            agent_name=run.agent_name,
            created_at=report.created_at,
        )
    )
