"""What the video agents ask models for, what they return, and the video endpoints."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import ContentType, Platform
from app.schemas.base import RecordSchema
from app.schemas.creator_input import paragraph
from app.video.schemas import FrameObservation, TranscriptSegment, VideoInfo


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# What a vision model answers


class FrameDraft(_Strict):
    label: str
    is_unclear: bool
    scene: str
    objects: list[str]
    activities: list[str]
    visible_text: list[str]
    context: str | None


class FrameDrafts(_Strict):
    frames: list[FrameDraft]


# What a language model answers about the whole video


class VideoCategory(StrEnum):
    HOW_TO = "how_to"
    EDUCATION = "education"
    REVIEW = "review"
    VLOG = "vlog"
    INTERVIEW = "interview"
    NEWS = "news"
    COMEDY = "comedy"
    ENTERTAINMENT = "entertainment"
    MUSIC = "music"
    GAMING = "gaming"
    SPORTS = "sports"
    FOOD = "food"
    TRAVEL = "travel"
    FASHION_BEAUTY = "fashion_beauty"
    HEALTH_FITNESS = "health_fitness"
    TECHNOLOGY = "technology"
    BUSINESS = "business"
    OTHER = "other"


class StatementDraft(_Strict):
    text: str
    evidence: list[str]


class TopicDraft(_Strict):
    name: str
    evidence: list[str]


class CategoryDraft(_Strict):
    name: VideoCategory
    evidence: list[str]


class KeyMomentDraft(_Strict):
    title: str
    description: str
    evidence: list[str]


class VideoDraft(_Strict):
    summary: list[StatementDraft]
    topics: list[TopicDraft]
    category: CategoryDraft
    key_moments: list[KeyMomentDraft]


# What is saved


class Signal(StrEnum):
    """Where something was noticed. Derived from the labels, not by a model."""

    SPEECH = "speech"
    PICTURES = "pictures"


class SignalStatus(StrEnum):
    ANALYZED = "analyzed"
    # Some parts failed. `limitations` says how many.
    PARTLY_ANALYZED = "partly_analyzed"
    # There is no sound, or no speech in it.
    NOTHING_FOUND = "nothing_found"
    FAILED = "failed"
    # This installation is not set up for it.
    NOT_CONFIGURED = "not_configured"
    # This agent leaves it out, for comparisons.
    NOT_USED = "not_used"


class _Supported(BaseModel):
    # Labels of transcript segments ("a1") and of frames ("v1").
    evidence: list[str]
    signals: list[Signal]


class VideoStatement(_Supported):
    text: str


class VideoTopic(_Supported):
    name: str


class VideoCategoryResult(_Supported):
    name: VideoCategory


class KeyMoment(_Supported):
    title: str
    description: str
    # Seconds, from the times of the evidence.
    start: float
    end: float


class Speaker(BaseModel):
    # As the service calls them, such as "A". Nobody finds out who they are.
    name: str
    speaking_seconds: float


class VideoUnderstanding(BaseModel):
    speech: SignalStatus
    pictures: SignalStatus
    summary: list[VideoStatement]
    topics: list[VideoTopic]
    category: VideoCategoryResult | None
    key_moments: list[KeyMoment]
    speakers: list[Speaker] | None = Field(
        description="Null if the transcription does not tell speakers apart reliably"
    )
    # How far apart the pictures are that were looked at.
    frame_interval_seconds: float | None
    transcription_model: str | None
    vision_model: str | None
    limitations: list[str]


class VideoAnalysisResult(BaseModel):
    """What the workflow returns. It is kept when a video is deleted, so it has nothing of
    what was said or seen."""

    video_id: UUID
    speech: SignalStatus
    pictures: SignalStatus
    transcript_segments: int
    frames: int
    key_moments: int


class VideoAnalysisRead(RecordSchema):
    id: UUID
    content_asset_id: UUID
    agent_run_id: UUID | None
    agent_name: str
    transcript: list[TranscriptSegment]
    frames: list[FrameObservation]
    result: VideoUnderstanding
    created_at: datetime
    updated_at: datetime


# Endpoints

# The second one leaves out the pictures, for comparisons.
VideoAgentName = Literal["video_intelligence", "video_intelligence_transcript_only"]


class VideoRead(BaseModel):
    """Without where the file is stored, which concerns only us."""

    id: UUID
    content_item_id: UUID
    title: str | None
    platform: Platform
    content_type: ContentType
    mime_type: str
    size_bytes: int
    info: VideoInfo
    consented_services: list[str] = Field(
        description="Where you agreed that this video may be sent for its analysis"
    )
    created_at: datetime


class VideoPage(BaseModel):
    items: list[VideoRead]
    total: int = Field(description="How many videos there are, on all pages")
    limit: int
    offset: int


class VideoOptions(BaseModel):
    mime_types: list[str]
    max_upload_bytes: int
    max_total_bytes: int
    max_duration_seconds: int
    analyzes_speech: bool
    analyzes_pictures: bool
    external_services: list[str] = Field(
        description="The hosts to which an analysis sends the sound, pictures, or"
        " transcript. Show them before asking for `agree_to_external_processing`."
    )


class VideoAnalysisRequest(_Strict):
    agree_to_external_processing: bool = Field(
        default=False,
        description="Needed once for each video if `external_services` is not empty, and"
        " again if there are new ones",
    )
    user_request: Annotated[str, paragraph(2_000)] = "Analyze this video."
    agent_name: VideoAgentName = "video_intelligence"
