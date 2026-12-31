"""Users, their creator profiles, and the social accounts they connect."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import SecretStr
from sqlalchemy import ForeignKey, Index, String, Text, UniqueConstraint, func, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, UUIDPrimaryKey, enum_column
from app.db.types import EncryptedSecret
from app.models.enums import AccountStatus, Platform, UserRole

if TYPE_CHECKING:
    from app.models.agents import AgentRun, CreatorMemory, ResearchReport
    from app.models.content import Campaign, ContentItem


class User(UUIDPrimaryKey, Timestamps, Base):
    """A person who uses CreatorOS."""

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str | None] = mapped_column(String(200))
    # False blocks login and ends existing sessions.
    is_active: Mapped[bool] = mapped_column(server_default=true())
    role: Mapped[UserRole] = mapped_column(
        enum_column(UserRole, "role"), server_default=UserRole.CREATOR
    )
    # An Argon2 hash. Null means that the user cannot log in with a password.
    password_hash: Mapped[str | None] = mapped_column(String(255))

    creator_profile: Mapped[CreatorProfile | None] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )

    # Addresses that differ only in upper and lower case are the same person.
    __table_args__ = (Index("uq_users_email_lower", func.lower(email), unique=True),)


class CreatorProfile(UUIDPrimaryKey, Timestamps, Base):
    """Who the creator is. Everything belonging to a creator hangs off this row."""

    __tablename__ = "creator_profiles"

    # Unique: one profile per user. Drop the constraint to allow several.
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True
    )
    name: Mapped[str] = mapped_column(String(200))
    niche: Mapped[str | None] = mapped_column(String(200))
    bio: Mapped[str | None] = mapped_column(Text)
    target_audience: Mapped[str | None] = mapped_column(Text)
    # Tone included.
    brand_voice: Mapped[str | None] = mapped_column(Text)
    # A BCP 47 tag such as "en" or "pt-BR".
    preferred_language: Mapped[str | None] = mapped_column(String(35))
    # Free text, because it often differs by platform or season.
    posting_frequency: Mapped[str | None] = mapped_column(String(200))
    # Values of Platform and ContentType. The API validates them, not the database.
    primary_platforms: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default="{}"
    )
    preferred_formats: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default="{}"
    )
    content_goals: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    topics_to_avoid: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    # Handles or public profile URLs, as the creator typed them.
    competitors: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    # An IANA name such as "Asia/Kolkata", for scheduling.
    timezone: Mapped[str] = mapped_column(String(64), server_default="UTC")

    user: Mapped[User] = relationship(back_populates="creator_profile")
    social_accounts: Mapped[list[SocialAccount]] = relationship(
        back_populates="creator_profile",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    campaigns: Mapped[list[Campaign]] = relationship(
        back_populates="creator_profile",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    content_items: Mapped[list[ContentItem]] = relationship(
        back_populates="creator_profile",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    agent_runs: Mapped[list[AgentRun]] = relationship(
        back_populates="creator_profile",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    memories: Mapped[list[CreatorMemory]] = relationship(
        back_populates="creator_profile",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    research_reports: Mapped[list[ResearchReport]] = relationship(
        back_populates="creator_profile",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class SocialAccount(UUIDPrimaryKey, Timestamps, Base):
    """A connected YouTube channel or Instagram account."""

    __tablename__ = "social_accounts"
    __table_args__ = (
        # Also serves lookups by creator_profile_id alone.
        UniqueConstraint(
            "creator_profile_id",
            "platform",
            "platform_account_id",
            name="uq_social_accounts_creator_account",
        ),
    )

    creator_profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("creator_profiles.id", ondelete="CASCADE")
    )
    platform: Mapped[Platform] = mapped_column(enum_column(Platform, "platform"))
    platform_account_id: Mapped[str] = mapped_column(String(255))
    username: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[AccountStatus] = mapped_column(
        enum_column(AccountStatus, "status"), server_default=AccountStatus.CONNECTED
    )

    access_token: Mapped[SecretStr | None] = mapped_column(EncryptedSecret)
    refresh_token: Mapped[SecretStr | None] = mapped_column(EncryptedSecret)
    token_expires_at: Mapped[datetime | None]
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")

    # When the creator agreed to their data being used. Null means they have not.
    data_consent_at: Mapped[datetime | None]

    creator_profile: Mapped[CreatorProfile] = relationship(
        back_populates="social_accounts"
    )
    content_items: Mapped[list[ContentItem]] = relationship(
        back_populates="social_account", passive_deletes=True
    )
