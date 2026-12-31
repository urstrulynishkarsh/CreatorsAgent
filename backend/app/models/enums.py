"""Allowed values of the status and type columns."""

from enum import StrEnum


class UserRole(StrEnum):
    CREATOR = "creator"
    ADMIN = "admin"


class Platform(StrEnum):
    YOUTUBE = "youtube"
    INSTAGRAM = "instagram"


class AccountStatus(StrEnum):
    CONNECTED = "connected"
    EXPIRED = "expired"
    REVOKED = "revoked"


class CampaignStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class ContentType(StrEnum):
    VIDEO = "video"
    SHORT = "short"
    REEL = "reel"
    POST = "post"
    CAROUSEL = "carousel"
    STORY = "story"


class ContentStatus(StrEnum):
    IDEA = "idea"
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    SCHEDULED = "scheduled"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class AssetType(StrEnum):
    VIDEO = "video"
    IMAGE = "image"
    AUDIO = "audio"
    THUMBNAIL = "thumbnail"
    SUBTITLES = "subtitles"
    DOCUMENT = "document"


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    # Only workflows: paused until the creator decides.
    AWAITING_APPROVAL = "awaiting_approval"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class MemoryKind(StrEnum):
    STYLE = "style"
    AUDIENCE = "audience"
    GOAL = "goal"
    PREFERENCE = "preference"
    PAST_CONTENT = "past_content"
    ACCEPTED_SUGGESTION = "accepted_suggestion"
    REJECTED_SUGGESTION = "rejected_suggestion"
    CORRECTION = "correction"
    PERFORMANCE_INSIGHT = "performance_insight"
    GENERAL = "general"


class MemoryStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class MemorySource(StrEnum):
    CREATOR = "creator"
    AGENT = "agent"


class ReportType(StrEnum):
    TREND = "trend"
    COMPETITOR = "competitor"
    AUDIENCE = "audience"
    # The creator's own numbers, from accounts that they connected.
    ANALYTICS = "analytics"
    STRATEGY = "strategy"
    OTHER = "other"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class EvaluatorType(StrEnum):
    HUMAN = "human"
    MODEL = "model"
    RULE = "rule"


class ActorType(StrEnum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"
