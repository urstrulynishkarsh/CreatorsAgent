"""Users, creator profiles, and social accounts."""

from datetime import datetime
from uuid import UUID

from app.models.enums import AccountStatus, ContentType, Platform, UserRole
from app.schemas.base import RecordSchema


class UserRead(RecordSchema):
    """Leaves out the password hash, which must never be returned."""

    id: UUID
    email: str
    display_name: str | None
    is_active: bool
    role: UserRole
    created_at: datetime
    updated_at: datetime


class CreatorProfileRead(RecordSchema):
    id: UUID
    user_id: UUID
    name: str
    niche: str | None
    bio: str | None
    target_audience: str | None
    brand_voice: str | None
    preferred_language: str | None
    posting_frequency: str | None
    primary_platforms: list[Platform]
    preferred_formats: list[ContentType]
    content_goals: list[str]
    topics_to_avoid: list[str]
    competitors: list[str]
    timezone: str
    created_at: datetime
    updated_at: datetime


class SocialAccountRead(RecordSchema):
    """Leaves out the OAuth tokens, which must never be returned."""

    id: UUID
    creator_profile_id: UUID
    platform: Platform
    platform_account_id: str
    username: str | None
    status: AccountStatus
    token_expires_at: datetime | None
    scopes: list[str]
    data_consent_at: datetime | None
    created_at: datetime
    updated_at: datetime
