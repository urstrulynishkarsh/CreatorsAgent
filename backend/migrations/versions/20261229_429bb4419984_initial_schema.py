"""initial schema

Revision ID: 429bb4419984
Revises: 
Create Date: 2026-12-29 15:34:07.429934+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = '429bb4419984'
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Needs a superuser, or a database owner where pgvector is a trusted extension.
    op.execute('CREATE EXTENSION IF NOT EXISTS vector')
    op.create_table('users',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('email', sa.String(length=320), nullable=False),
    sa.Column('display_name', sa.String(length=200), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_users'))
    )
    op.create_index('uq_users_email_lower', 'users', [sa.literal_column('lower(email)')], unique=True)
    op.create_table('creator_profiles',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('niche', sa.String(length=200), nullable=True),
    sa.Column('bio', sa.Text(), nullable=True),
    sa.Column('target_audience', sa.Text(), nullable=True),
    sa.Column('brand_voice', sa.Text(), nullable=True),
    sa.Column('timezone', sa.String(length=64), server_default='UTC', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_creator_profiles_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_creator_profiles')),
    sa.UniqueConstraint('user_id', name=op.f('uq_creator_profiles_user_id'))
    )
    op.create_table('campaigns',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('creator_profile_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('goal', sa.Text(), nullable=True),
    sa.Column('status', sa.Enum('draft', 'active', 'paused', 'completed', 'archived', name='status', native_enum=False, create_constraint=True, length=32), server_default='draft', nullable=False),
    sa.Column('starts_on', sa.Date(), nullable=True),
    sa.Column('ends_on', sa.Date(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('ends_on >= starts_on', name=op.f('ck_campaigns_dates_in_order')),
    sa.ForeignKeyConstraint(['creator_profile_id'], ['creator_profiles.id'], name=op.f('fk_campaigns_creator_profile_id_creator_profiles'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_campaigns'))
    )
    op.create_index(op.f('ix_campaigns_creator_profile_id_status'), 'campaigns', ['creator_profile_id', 'status'], unique=False)
    op.create_table('social_accounts',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('creator_profile_id', sa.Uuid(), nullable=False),
    sa.Column('platform', sa.Enum('youtube', 'instagram', name='platform', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('platform_account_id', sa.String(length=255), nullable=False),
    sa.Column('username', sa.String(length=255), nullable=True),
    sa.Column('status', sa.Enum('connected', 'expired', 'revoked', name='status', native_enum=False, create_constraint=True, length=32), server_default='connected', nullable=False),
    sa.Column('access_token', sa.Text(), nullable=True),
    sa.Column('refresh_token', sa.Text(), nullable=True),
    sa.Column('token_expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('scopes', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False),
    sa.Column('data_consent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['creator_profile_id'], ['creator_profiles.id'], name=op.f('fk_social_accounts_creator_profile_id_creator_profiles'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_social_accounts')),
    sa.UniqueConstraint('creator_profile_id', 'platform', 'platform_account_id', name='uq_social_accounts_creator_account')
    )
    op.create_table('content_items',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('creator_profile_id', sa.Uuid(), nullable=False),
    sa.Column('campaign_id', sa.Uuid(), nullable=True),
    sa.Column('social_account_id', sa.Uuid(), nullable=True),
    sa.Column('platform', sa.Enum('youtube', 'instagram', name='platform', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('content_type', sa.Enum('video', 'short', 'reel', 'post', 'carousel', 'story', name='content_type', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('status', sa.Enum('idea', 'draft', 'in_review', 'approved', 'scheduled', 'published', 'archived', name='status', native_enum=False, create_constraint=True, length=32), server_default='idea', nullable=False),
    sa.Column('title', sa.String(length=500), nullable=True),
    sa.Column('body', sa.Text(), nullable=True),
    sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('platform_content_id', sa.String(length=255), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status <> 'published' OR published_at IS NOT NULL", name=op.f('ck_content_items_published_has_time')),
    sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], name=op.f('fk_content_items_campaign_id_campaigns'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['creator_profile_id'], ['creator_profiles.id'], name=op.f('fk_content_items_creator_profile_id_creator_profiles'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['social_account_id'], ['social_accounts.id'], name=op.f('fk_content_items_social_account_id_social_accounts'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_content_items')),
    sa.UniqueConstraint('social_account_id', 'platform_content_id', name=op.f('uq_content_items_social_account_id_platform_content_id'))
    )
    op.create_index(op.f('ix_content_items_campaign_id'), 'content_items', ['campaign_id'], unique=False)
    op.create_index(op.f('ix_content_items_creator_profile_id_published_at'), 'content_items', ['creator_profile_id', 'published_at'], unique=False)
    op.create_index(op.f('ix_content_items_creator_profile_id_status'), 'content_items', ['creator_profile_id', 'status'], unique=False)
    op.create_table('agent_runs',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('creator_profile_id', sa.Uuid(), nullable=False),
    sa.Column('parent_run_id', sa.Uuid(), nullable=True),
    sa.Column('campaign_id', sa.Uuid(), nullable=True),
    sa.Column('content_item_id', sa.Uuid(), nullable=True),
    sa.Column('agent_name', sa.String(length=100), nullable=False),
    sa.Column('status', sa.Enum('queued', 'running', 'succeeded', 'failed', 'cancelled', name='status', native_enum=False, create_constraint=True, length=32), server_default='queued', nullable=False),
    sa.Column('model_version', sa.String(length=200), nullable=True),
    sa.Column('prompt', sa.Text(), nullable=True),
    sa.Column('config', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('input', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
    sa.Column('output', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('input_tokens', sa.BigInteger(), nullable=True),
    sa.Column('output_tokens', sa.BigInteger(), nullable=True),
    sa.Column('cost_usd', sa.Numeric(precision=12, scale=6), nullable=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('finished_at >= started_at', name=op.f('ck_agent_runs_times_in_order')),
    sa.CheckConstraint('input_tokens >= 0 AND output_tokens >= 0 AND cost_usd >= 0', name=op.f('ck_agent_runs_usage_not_negative')),
    sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], name=op.f('fk_agent_runs_campaign_id_campaigns'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['content_item_id'], ['content_items.id'], name=op.f('fk_agent_runs_content_item_id_content_items'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['creator_profile_id'], ['creator_profiles.id'], name=op.f('fk_agent_runs_creator_profile_id_creator_profiles'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['parent_run_id'], ['agent_runs.id'], name=op.f('fk_agent_runs_parent_run_id_agent_runs'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_runs'))
    )
    op.create_index(op.f('ix_agent_runs_campaign_id'), 'agent_runs', ['campaign_id'], unique=False)
    op.create_index(op.f('ix_agent_runs_content_item_id'), 'agent_runs', ['content_item_id'], unique=False)
    op.create_index(op.f('ix_agent_runs_creator_profile_id_created_at'), 'agent_runs', ['creator_profile_id', 'created_at'], unique=False)
    op.create_index(op.f('ix_agent_runs_parent_run_id'), 'agent_runs', ['parent_run_id'], unique=False)
    op.create_index(op.f('ix_agent_runs_status_created_at'), 'agent_runs', ['status', 'created_at'], unique=False)
    op.create_table('content_assets',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('content_item_id', sa.Uuid(), nullable=False),
    sa.Column('asset_type', sa.Enum('video', 'image', 'audio', 'thumbnail', 'subtitles', 'document', name='asset_type', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('storage_uri', sa.Text(), nullable=False),
    sa.Column('mime_type', sa.String(length=127), nullable=True),
    sa.Column('size_bytes', sa.BigInteger(), nullable=True),
    sa.Column('duration_seconds', sa.Numeric(precision=12, scale=3), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('duration_seconds >= 0', name=op.f('ck_content_assets_duration_not_negative')),
    sa.CheckConstraint('size_bytes >= 0', name=op.f('ck_content_assets_size_not_negative')),
    sa.ForeignKeyConstraint(['content_item_id'], ['content_items.id'], name=op.f('fk_content_assets_content_item_id_content_items'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_content_assets'))
    )
    op.create_index(op.f('ix_content_assets_content_item_id'), 'content_assets', ['content_item_id'], unique=False)
    op.create_table('content_metrics',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('content_item_id', sa.Uuid(), nullable=False),
    sa.Column('captured_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('views', sa.BigInteger(), nullable=True),
    sa.Column('likes', sa.BigInteger(), nullable=True),
    sa.Column('comments', sa.BigInteger(), nullable=True),
    sa.Column('shares', sa.BigInteger(), nullable=True),
    sa.Column('saves', sa.BigInteger(), nullable=True),
    sa.Column('watch_time_seconds', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('views >= 0 AND likes >= 0 AND comments >= 0 AND shares >= 0 AND saves >= 0 AND watch_time_seconds >= 0', name=op.f('ck_content_metrics_not_negative')),
    sa.ForeignKeyConstraint(['content_item_id'], ['content_items.id'], name=op.f('fk_content_metrics_content_item_id_content_items'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_content_metrics')),
    sa.UniqueConstraint('content_item_id', 'captured_at', name=op.f('uq_content_metrics_content_item_id_captured_at'))
    )
    op.create_table('agent_events',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('agent_run_id', sa.Uuid(), nullable=False),
    sa.Column('sequence', sa.Integer(), nullable=False),
    sa.Column('event_type', sa.String(length=64), nullable=False),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['agent_run_id'], ['agent_runs.id'], name=op.f('fk_agent_events_agent_run_id_agent_runs'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_events')),
    sa.UniqueConstraint('agent_run_id', 'sequence', name=op.f('uq_agent_events_agent_run_id_sequence'))
    )
    op.create_table('approvals',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('content_item_id', sa.Uuid(), nullable=False),
    sa.Column('requested_by_run_id', sa.Uuid(), nullable=True),
    sa.Column('decided_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('status', sa.Enum('pending', 'approved', 'rejected', name='status', native_enum=False, create_constraint=True, length=32), server_default='pending', nullable=False),
    sa.Column('comment', sa.Text(), nullable=True),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(status = 'pending') = (decided_at IS NULL)", name=op.f('ck_approvals_decision_has_time')),
    sa.ForeignKeyConstraint(['content_item_id'], ['content_items.id'], name=op.f('fk_approvals_content_item_id_content_items'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['decided_by_user_id'], ['users.id'], name=op.f('fk_approvals_decided_by_user_id_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['requested_by_run_id'], ['agent_runs.id'], name=op.f('fk_approvals_requested_by_run_id_agent_runs'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_approvals'))
    )
    op.create_index(op.f('ix_approvals_content_item_id_created_at'), 'approvals', ['content_item_id', 'created_at'], unique=False)
    op.create_index(op.f('ix_approvals_decided_by_user_id'), 'approvals', ['decided_by_user_id'], unique=False)
    op.create_index(op.f('ix_approvals_requested_by_run_id'), 'approvals', ['requested_by_run_id'], unique=False)
    op.create_index('uq_approvals_one_pending_per_item', 'approvals', ['content_item_id'], unique=True, postgresql_where=sa.text("status = 'pending'"))
    op.create_table('audit_logs',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('actor_type', sa.Enum('user', 'agent', 'system', name='actor_type', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=True),
    sa.Column('agent_run_id', sa.Uuid(), nullable=True),
    sa.Column('action', sa.String(length=100), nullable=False),
    sa.Column('entity_type', sa.String(length=64), nullable=True),
    sa.Column('entity_id', sa.String(length=64), nullable=True),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['agent_run_id'], ['agent_runs.id'], name=op.f('fk_audit_logs_agent_run_id_agent_runs'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_audit_logs_user_id_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_audit_logs'))
    )
    op.create_index(op.f('ix_audit_logs_agent_run_id'), 'audit_logs', ['agent_run_id'], unique=False)
    op.create_index(op.f('ix_audit_logs_created_at'), 'audit_logs', ['created_at'], unique=False)
    op.create_index(op.f('ix_audit_logs_entity_type_entity_id'), 'audit_logs', ['entity_type', 'entity_id'], unique=False)
    op.create_index(op.f('ix_audit_logs_user_id_created_at'), 'audit_logs', ['user_id', 'created_at'], unique=False)
    op.create_table('creator_memories',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('creator_profile_id', sa.Uuid(), nullable=False),
    sa.Column('source_run_id', sa.Uuid(), nullable=True),
    sa.Column('kind', sa.Enum('style', 'audience', 'goal', 'preference', 'past_content', name='kind', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('source', sa.Enum('creator', 'agent', name='source', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('embedding', Vector(1536), nullable=True),
    sa.Column('embedding_model', sa.String(length=200), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('(embedding IS NULL) = (embedding_model IS NULL)', name=op.f('ck_creator_memories_embedding_has_model')),
    sa.ForeignKeyConstraint(['creator_profile_id'], ['creator_profiles.id'], name=op.f('fk_creator_memories_creator_profile_id_creator_profiles'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['source_run_id'], ['agent_runs.id'], name=op.f('fk_creator_memories_source_run_id_agent_runs'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_creator_memories'))
    )
    op.create_index(op.f('ix_creator_memories_creator_profile_id_kind'), 'creator_memories', ['creator_profile_id', 'kind'], unique=False)
    op.create_index(op.f('ix_creator_memories_source_run_id'), 'creator_memories', ['source_run_id'], unique=False)
    op.create_table('evaluation_results',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('agent_run_id', sa.Uuid(), nullable=True),
    sa.Column('content_item_id', sa.Uuid(), nullable=True),
    sa.Column('metric', sa.String(length=100), nullable=False),
    sa.Column('score', sa.Double(), nullable=False),
    sa.Column('evaluator_type', sa.Enum('human', 'model', 'rule', name='evaluator_type', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('evaluator', sa.String(length=200), nullable=False),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('agent_run_id IS NOT NULL OR content_item_id IS NOT NULL', name=op.f('ck_evaluation_results_has_subject')),
    sa.ForeignKeyConstraint(['agent_run_id'], ['agent_runs.id'], name=op.f('fk_evaluation_results_agent_run_id_agent_runs'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['content_item_id'], ['content_items.id'], name=op.f('fk_evaluation_results_content_item_id_content_items'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_evaluation_results'))
    )
    op.create_index(op.f('ix_evaluation_results_agent_run_id'), 'evaluation_results', ['agent_run_id'], unique=False)
    op.create_index(op.f('ix_evaluation_results_content_item_id'), 'evaluation_results', ['content_item_id'], unique=False)
    op.create_index(op.f('ix_evaluation_results_metric_created_at'), 'evaluation_results', ['metric', 'created_at'], unique=False)
    op.create_table('research_reports',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('creator_profile_id', sa.Uuid(), nullable=False),
    sa.Column('campaign_id', sa.Uuid(), nullable=True),
    sa.Column('agent_run_id', sa.Uuid(), nullable=True),
    sa.Column('report_type', sa.Enum('trend', 'competitor', 'audience', 'other', name='report_type', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('title', sa.String(length=500), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('sources', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['agent_run_id'], ['agent_runs.id'], name=op.f('fk_research_reports_agent_run_id_agent_runs'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['campaign_id'], ['campaigns.id'], name=op.f('fk_research_reports_campaign_id_campaigns'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['creator_profile_id'], ['creator_profiles.id'], name=op.f('fk_research_reports_creator_profile_id_creator_profiles'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_research_reports'))
    )
    op.create_index(op.f('ix_research_reports_agent_run_id'), 'research_reports', ['agent_run_id'], unique=False)
    op.create_index(op.f('ix_research_reports_campaign_id'), 'research_reports', ['campaign_id'], unique=False)
    op.create_index(op.f('ix_research_reports_creator_profile_id_created_at'), 'research_reports', ['creator_profile_id', 'created_at'], unique=False)


def downgrade() -> None:
    """Deletes every table and all data in them."""
    op.drop_index(op.f('ix_research_reports_creator_profile_id_created_at'), table_name='research_reports')
    op.drop_index(op.f('ix_research_reports_campaign_id'), table_name='research_reports')
    op.drop_index(op.f('ix_research_reports_agent_run_id'), table_name='research_reports')
    op.drop_table('research_reports')
    op.drop_index(op.f('ix_evaluation_results_metric_created_at'), table_name='evaluation_results')
    op.drop_index(op.f('ix_evaluation_results_content_item_id'), table_name='evaluation_results')
    op.drop_index(op.f('ix_evaluation_results_agent_run_id'), table_name='evaluation_results')
    op.drop_table('evaluation_results')
    op.drop_index(op.f('ix_creator_memories_source_run_id'), table_name='creator_memories')
    op.drop_index(op.f('ix_creator_memories_creator_profile_id_kind'), table_name='creator_memories')
    op.drop_table('creator_memories')
    op.drop_index(op.f('ix_audit_logs_user_id_created_at'), table_name='audit_logs')
    op.drop_index(op.f('ix_audit_logs_entity_type_entity_id'), table_name='audit_logs')
    op.drop_index(op.f('ix_audit_logs_created_at'), table_name='audit_logs')
    op.drop_index(op.f('ix_audit_logs_agent_run_id'), table_name='audit_logs')
    op.drop_table('audit_logs')
    op.drop_index('uq_approvals_one_pending_per_item', table_name='approvals', postgresql_where=sa.text("status = 'pending'"))
    op.drop_index(op.f('ix_approvals_requested_by_run_id'), table_name='approvals')
    op.drop_index(op.f('ix_approvals_decided_by_user_id'), table_name='approvals')
    op.drop_index(op.f('ix_approvals_content_item_id_created_at'), table_name='approvals')
    op.drop_table('approvals')
    op.drop_table('agent_events')
    op.drop_table('content_metrics')
    op.drop_index(op.f('ix_content_assets_content_item_id'), table_name='content_assets')
    op.drop_table('content_assets')
    op.drop_index(op.f('ix_agent_runs_status_created_at'), table_name='agent_runs')
    op.drop_index(op.f('ix_agent_runs_parent_run_id'), table_name='agent_runs')
    op.drop_index(op.f('ix_agent_runs_creator_profile_id_created_at'), table_name='agent_runs')
    op.drop_index(op.f('ix_agent_runs_content_item_id'), table_name='agent_runs')
    op.drop_index(op.f('ix_agent_runs_campaign_id'), table_name='agent_runs')
    op.drop_table('agent_runs')
    op.drop_index(op.f('ix_content_items_creator_profile_id_status'), table_name='content_items')
    op.drop_index(op.f('ix_content_items_creator_profile_id_published_at'), table_name='content_items')
    op.drop_index(op.f('ix_content_items_campaign_id'), table_name='content_items')
    op.drop_table('content_items')
    op.drop_table('social_accounts')
    op.drop_index(op.f('ix_campaigns_creator_profile_id_status'), table_name='campaigns')
    op.drop_table('campaigns')
    op.drop_table('creator_profiles')
    op.drop_index('uq_users_email_lower', table_name='users')
    op.drop_table('users')
    # The vector extension stays: it may have been there before, or be in use elsewhere.
