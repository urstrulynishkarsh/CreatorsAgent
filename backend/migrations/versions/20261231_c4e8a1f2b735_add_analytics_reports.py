"""add analytics reports

Revision ID: c4e8a1f2b735
Revises: b52e6d1f8a07
Create Date: 2026-12-31 15:00:00.000000+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = 'c4e8a1f2b735'
down_revision: str | Sequence[str] | None = 'b52e6d1f8a07'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


OLD_TYPES = "'trend', 'competitor', 'audience', 'other'"


def upgrade() -> None:
    op.drop_constraint(op.f('ck_research_reports_report_type'), 'research_reports', type_='check')
    op.create_check_constraint('report_type', 'research_reports', f"report_type IN ({OLD_TYPES}, 'analytics')")


def downgrade() -> None:
    """Fails without changing anything while there are analytics reports."""
    op.drop_constraint(op.f('ck_research_reports_report_type'), 'research_reports', type_='check')
    op.create_check_constraint('report_type', 'research_reports', f"report_type IN ({OLD_TYPES})")
