"""add workflow leases

Revision ID: b52e6d1f8a07
Revises: 7c1f0a9d24be
Create Date: 2026-12-31 11:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = 'b52e6d1f8a07'
down_revision: str | Sequence[str] | None = '7c1f0a9d24be'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column('agent_runs', sa.Column('lease_token', sa.Uuid(), nullable=True))
    op.add_column('agent_runs', sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('agent_runs', 'lease_expires_at')
    op.drop_column('agent_runs', 'lease_token')
