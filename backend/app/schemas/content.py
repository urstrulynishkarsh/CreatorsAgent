"""Campaigns, content items, assets, and metrics."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.models.enums import (
    AssetType,
    CampaignStatus,
    ContentStatus,
    ContentType,
    Platform,
)
from app.schemas.base import RecordSchema


class CampaignRead(RecordSchema):
    id: UUID
    creator_profile_id: UUID
    name: str
    goal: str | None
    status: CampaignStatus
    starts_on: date | None
    ends_on: date | None
    created_at: datetime
    updated_at: datetime


class ContentItemRead(RecordSchema):
    id: UUID
    creator_profile_id: UUID
    campaign_id: UUID | None
    social_account_id: UUID | None
    platform: Platform
    content_type: ContentType
    status: ContentStatus
    title: str | None
    body: str | None
    scheduled_at: datetime | None
    published_at: datetime | None
    platform_content_id: str | None
    created_at: datetime
    updated_at: datetime


class ContentAssetRead(RecordSchema):
    id: UUID
    content_item_id: UUID
    asset_type: AssetType
    storage_uri: str
    mime_type: str | None
    size_bytes: int | None
    duration_seconds: Decimal | None
    media_info: dict[str, Any] | None
    consented_services: list[str]
    consented_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ContentMetricRead(RecordSchema):
    id: int
    content_item_id: UUID
    captured_at: datetime
    views: int | None
    likes: int | None
    comments: int | None
    shares: int | None
    saves: int | None
    watch_time_seconds: int | None
    created_at: datetime
