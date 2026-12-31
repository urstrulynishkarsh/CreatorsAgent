"""add awaiting approval status

Revision ID: 7c1f0a9d24be
Revises: 468e1970cd16
Create Date: 2026-12-31 09:00:00.000000+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = '7c1f0a9d24be'
down_revision: str | Sequence[str] | None = '468e1970cd16'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


OLD_STATUSES = "'queued', 'running', 'succeeded', 'failed', 'cancelled'"


def upgrade() -> None:
    op.drop_constraint(op.f('ck_agent_runs_status'), 'agent_runs', type_='check')
    op.create_check_constraint('status', 'agent_runs', f"status IN ({OLD_STATUSES}, 'awaiting_approval')")


def downgrade() -> None:
    """Fails without changing anything while a workflow waits for approval."""
    op.drop_constraint(op.f('ck_agent_runs_status'), 'agent_runs', type_='check')
    op.create_check_constraint('status', 'agent_runs', f"status IN ({OLD_STATUSES})")
