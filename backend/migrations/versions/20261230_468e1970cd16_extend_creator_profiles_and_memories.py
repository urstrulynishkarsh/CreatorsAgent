"""extend creator profiles and memories

Revision ID: 468e1970cd16
Revises: 293475ebddb8
Create Date: 2026-12-30 17:19:48.534911+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '468e1970cd16'
down_revision: str | Sequence[str] | None = '293475ebddb8'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


OLD_KINDS = "'style', 'audience', 'goal', 'preference', 'past_content'"
NEW_KINDS = (
    "'accepted_suggestion', 'rejected_suggestion', 'correction',"
    " 'performance_insight', 'general'"
)


def upgrade() -> None:
    """Only adds columns and allowed values, so existing rows stay as they are."""
    # Alembic does not detect any of these CHECK constraints.
    op.drop_constraint(op.f('ck_creator_memories_kind'), 'creator_memories', type_='check')
    op.create_check_constraint('kind', 'creator_memories', f"kind IN ({OLD_KINDS}, {NEW_KINDS})")
    op.add_column('creator_memories', sa.Column('status', sa.String(length=32), server_default='active', nullable=False))
    op.create_check_constraint('status', 'creator_memories', "status IN ('active', 'archived')")
    op.add_column('creator_memories', sa.Column('confidence', sa.Double(), nullable=True))
    op.create_check_constraint('confidence_in_range', 'creator_memories', 'confidence BETWEEN 0 AND 1')
    op.add_column('creator_memories', sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False))
    op.create_index(op.f('ix_creator_memories_creator_profile_id_created_at'), 'creator_memories', ['creator_profile_id', 'created_at'], unique=False)
    op.add_column('creator_profiles', sa.Column('preferred_language', sa.String(length=35), nullable=True))
    op.add_column('creator_profiles', sa.Column('posting_frequency', sa.String(length=200), nullable=True))
    op.add_column('creator_profiles', sa.Column('primary_platforms', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False))
    op.add_column('creator_profiles', sa.Column('preferred_formats', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False))
    op.add_column('creator_profiles', sa.Column('content_goals', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False))
    op.add_column('creator_profiles', sa.Column('topics_to_avoid', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False))
    op.add_column('creator_profiles', sa.Column('competitors', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False))


def downgrade() -> None:
    """Deletes the contents of the new columns, so archived memories become active.

    Fails without changing anything while memories of the new kinds exist.
    """
    op.drop_constraint(op.f('ck_creator_memories_kind'), 'creator_memories', type_='check')
    op.create_check_constraint('kind', 'creator_memories', f"kind IN ({OLD_KINDS})")
    op.drop_column('creator_profiles', 'competitors')
    op.drop_column('creator_profiles', 'topics_to_avoid')
    op.drop_column('creator_profiles', 'content_goals')
    op.drop_column('creator_profiles', 'preferred_formats')
    op.drop_column('creator_profiles', 'primary_platforms')
    op.drop_column('creator_profiles', 'posting_frequency')
    op.drop_column('creator_profiles', 'preferred_language')
    op.drop_index(op.f('ix_creator_memories_creator_profile_id_created_at'), table_name='creator_memories')
    op.drop_column('creator_memories', 'details')
    op.drop_column('creator_memories', 'confidence')
    op.drop_column('creator_memories', 'status')
