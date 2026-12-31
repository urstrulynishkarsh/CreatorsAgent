"""add strategy reports

Revision ID: e91b4d7c2a56
Revises: c4e8a1f2b735
Create Date: 2026-12-31 18:00:00.000000+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = 'e91b4d7c2a56'
down_revision: str | Sequence[str] | None = 'c4e8a1f2b735'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


OLD_TYPES = "'trend', 'competitor', 'audience', 'other', 'analytics'"


def upgrade() -> None:
    op.drop_constraint(op.f('ck_research_reports_report_type'), 'research_reports', type_='check')
    op.create_check_constraint('report_type', 'research_reports', f"report_type IN ({OLD_TYPES}, 'strategy')")


def downgrade() -> None:
    """Fails without changing anything while there are strategy reports."""
    op.drop_constraint(op.f('ck_research_reports_report_type'), 'research_reports', type_='check')
    op.create_check_constraint('report_type', 'research_reports', f"report_type IN ({OLD_TYPES})")
