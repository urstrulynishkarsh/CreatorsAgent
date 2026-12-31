"""Database models. Importing this package registers all of them on Base.metadata.

Relationships are not loaded automatically: under asyncio, reading an unloaded one
raises MissingGreenlet. Request it in the query, for example with selectinload().
"""

from app.models.agents import AgentEvent, AgentRun, CreatorMemory, ResearchReport
from app.models.auth import AuthSession, RefreshToken
from app.models.content import (
    Campaign,
    ContentAsset,
    ContentItem,
    ContentMetric,
    VideoAnalysis,
)
from app.models.creators import CreatorProfile, SocialAccount, User
from app.models.governance import Approval, AuditLog, EvaluationResult

__all__ = [
    "AgentEvent",
    "AgentRun",
    "Approval",
    "AuditLog",
    "AuthSession",
    "Campaign",
    "ContentAsset",
    "ContentItem",
    "ContentMetric",
    "CreatorMemory",
    "CreatorProfile",
    "EvaluationResult",
    "RefreshToken",
    "ResearchReport",
    "SocialAccount",
    "User",
    "VideoAnalysis",
]
