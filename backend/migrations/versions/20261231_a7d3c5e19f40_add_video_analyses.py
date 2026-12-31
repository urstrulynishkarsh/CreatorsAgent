"""add video analyses

Revision ID: a7d3c5e19f40
Revises: e91b4d7c2a56
Create Date: 2026-12-31 21:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'a7d3c5e19f40'
down_revision: str | Sequence[str] | None = 'e91b4d7c2a56'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('video_analyses',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('content_asset_id', sa.Uuid(), nullable=False),
    sa.Column('agent_run_id', sa.Uuid(), nullable=True),
    sa.Column('agent_name', sa.String(length=100), nullable=False),
    sa.Column('transcript', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('frames', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('result', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['agent_run_id'], ['agent_runs.id'], name=op.f('fk_video_analyses_agent_run_id_agent_runs'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['content_asset_id'], ['content_assets.id'], name=op.f('fk_video_analyses_content_asset_id_content_assets'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_video_analyses')),
    sa.UniqueConstraint('content_asset_id', 'agent_name', name=op.f('uq_video_analyses_content_asset_id_agent_name'))
    )
    op.create_index(op.f('ix_video_analyses_agent_run_id'), 'video_analyses', ['agent_run_id'], unique=False)
    op.add_column('content_assets', sa.Column('media_info', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column('content_assets', sa.Column('consented_services', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False))
    op.add_column('content_assets', sa.Column('consented_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    """Uploaded files stay in MEDIA_PATH, but nothing can find them any more."""
    op.drop_column('content_assets', 'consented_at')
    op.drop_column('content_assets', 'consented_services')
    op.drop_column('content_assets', 'media_info')
    op.drop_index(op.f('ix_video_analyses_agent_run_id'), table_name='video_analyses')
    op.drop_table('video_analyses')
