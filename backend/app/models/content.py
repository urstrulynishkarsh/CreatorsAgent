"""Campaigns, the content in them, its files, and its performance."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey, enum_column
from app.models.enums import (
    AssetType,
    CampaignStatus,
    ContentStatus,
    ContentType,
    Platform,
)

if TYPE_CHECKING:
    from app.models.creators import CreatorProfile, SocialAccount
    from app.models.governance import Approval, EvaluationResult


class Campaign(UUIDPrimaryKey, Timestamps, Base):
    """A group of content items with a shared goal."""

    __tablename__ = "campaigns"
    __table_args__ = (
        CheckConstraint("ends_on >= starts_on", name="dates_in_order"),
        Index(None, "creator_profile_id", "status"),
    )

    creator_profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("creator_profiles.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(200))
    goal: Mapped[str | None] = mapped_column(Text)
    status: Mapped[CampaignStatus] = mapped_column(
        enum_column(CampaignStatus, "status"), server_default=CampaignStatus.DRAFT
    )
    starts_on: Mapped[date | None]
    ends_on: Mapped[date | None]

    creator_profile: Mapped[CreatorProfile] = relationship(back_populates="campaigns")
    content_items: Mapped[list[ContentItem]] = relationship(
        back_populates="campaign", passive_deletes=True
    )


class ContentItem(UUIDPrimaryKey, Timestamps, Base):
    """One video, reel, or post, from idea to publication."""

    __tablename__ = "content_items"
    __table_args__ = (
        CheckConstraint(
            "status <> 'published' OR published_at IS NOT NULL",
            name="published_has_time",
        ),
        # Importing the same post twice must not create a duplicate.
        UniqueConstraint("social_account_id", "platform_content_id"),
        Index(None, "creator_profile_id", "status"),
        Index(None, "creator_profile_id", "published_at"),
    )

    creator_profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("creator_profiles.id", ondelete="CASCADE")
    )
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("campaigns.id", ondelete="SET NULL"), index=True
    )
    # Null until the creator chooses which account to publish from.
    social_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="SET NULL")
    )
    platform: Mapped[Platform] = mapped_column(enum_column(Platform, "platform"))
    content_type: Mapped[ContentType] = mapped_column(
        enum_column(ContentType, "content_type")
    )
    status: Mapped[ContentStatus] = mapped_column(
        enum_column(ContentStatus, "status"), server_default=ContentStatus.IDEA
    )
    title: Mapped[str | None] = mapped_column(String(500))
    # The caption, description, or script.
    body: Mapped[str | None] = mapped_column(Text)
    scheduled_at: Mapped[datetime | None]
    # The platform's own publication time. Experiments split posts by this, so
    # never fill it with the time the row was imported.
    published_at: Mapped[datetime | None]
    platform_content_id: Mapped[str | None] = mapped_column(String(255))

    creator_profile: Mapped[CreatorProfile] = relationship(
        back_populates="content_items"
    )
    campaign: Mapped[Campaign | None] = relationship(back_populates="content_items")
    social_account: Mapped[SocialAccount | None] = relationship(
        back_populates="content_items"
    )
    assets: Mapped[list[ContentAsset]] = relationship(
        back_populates="content_item",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    metrics: Mapped[list[ContentMetric]] = relationship(
        back_populates="content_item",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ContentMetric.captured_at",
    )
    approvals: Mapped[list[Approval]] = relationship(
        back_populates="content_item",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Approval.created_at",
    )
    evaluations: Mapped[list[EvaluationResult]] = relationship(
        back_populates="content_item",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class ContentAsset(UUIDPrimaryKey, Timestamps, Base):
    """A file that belongs to a content item. The file itself is stored elsewhere.

    Whatever deletes the row must delete the file too: see app/services/videos.py.
    """

    __tablename__ = "content_assets"
    __table_args__ = (
        CheckConstraint("size_bytes >= 0", name="size_not_negative"),
        CheckConstraint("duration_seconds >= 0", name="duration_not_negative"),
    )

    content_item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("content_items.id", ondelete="CASCADE"), index=True
    )
    asset_type: Mapped[AssetType] = mapped_column(enum_column(AssetType, "asset_type"))
    # A permanent location. Do not store signed URLs, which contain credentials.
    storage_uri: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str | None] = mapped_column(String(127))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    duration_seconds: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    # What FFprobe says about a video: see VideoInfo in app/video/schemas.py.
    media_info: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # The hosts to which the creator agreed that this file may be sent.
    consented_services: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default="{}"
    )
    consented_at: Mapped[datetime | None]

    content_item: Mapped[ContentItem] = relationship(back_populates="assets")
    video_analyses: Mapped[list[VideoAnalysis]] = relationship(
        back_populates="content_asset",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class VideoAnalysis(UUIDPrimaryKey, Timestamps, Base):
    """What was heard and seen in an uploaded video.

    What people say in a video is private, so this is the only place that has it, and it
    is deleted together with the video.
    """

    __tablename__ = "video_analyses"
    __table_args__ = (
        # Repeating an analysis replaces it. Different agents can be compared.
        UniqueConstraint("content_asset_id", "agent_name"),
    )

    content_asset_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("content_assets.id", ondelete="CASCADE")
    )
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), index=True
    )
    agent_name: Mapped[str] = mapped_column(String(100))
    # The observations, with labels and times. `result` refers to them by label.
    transcript: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    frames: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)

    content_asset: Mapped[ContentAsset] = relationship(back_populates="video_analyses")


class ContentMetric(CreatedAt, Base):
    """A content item's totals at one moment. Add a row per measurement.

    Null means the platform did not report the number, which is not the same as 0.
    """

    __tablename__ = "content_metrics"
    __table_args__ = (
        # Also serves reading one item's history in order.
        UniqueConstraint("content_item_id", "captured_at"),
        CheckConstraint(
            "views >= 0 AND likes >= 0 AND comments >= 0 AND shares >= 0"
            " AND saves >= 0 AND watch_time_seconds >= 0",
            name="not_negative",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    content_item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("content_items.id", ondelete="CASCADE")
    )
    # When the numbers were true. created_at is when the row was stored.
    captured_at: Mapped[datetime]
    views: Mapped[int | None] = mapped_column(BigInteger)
    likes: Mapped[int | None] = mapped_column(BigInteger)
    comments: Mapped[int | None] = mapped_column(BigInteger)
    shares: Mapped[int | None] = mapped_column(BigInteger)
    saves: Mapped[int | None] = mapped_column(BigInteger)
    watch_time_seconds: Mapped[int | None] = mapped_column(BigInteger)

    content_item: Mapped[ContentItem] = relationship(back_populates="metrics")
