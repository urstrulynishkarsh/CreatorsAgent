"""What is known about a video, and what was heard and seen in it."""

from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import BaseModel, Field


class VideoInfo(BaseModel):
    """From FFprobe. What the file does not say is null."""

    duration_seconds: Decimal
    # As shown, so after turning videos that phones recorded sideways.
    width: int
    height: int
    frame_rate: float | None
    video_codec: str | None
    # Null if the video has no sound.
    audio_codec: str | None


class TranscriptSegment(BaseModel):
    label: str
    # Seconds from the beginning of the video.
    start: float
    end: float
    text: str
    speaker: str | None = Field(
        default=None, description="Set only if the service tells speakers apart"
    )


class FrameObservation(BaseModel):
    """What a vision model described in one still picture."""

    label: str
    # Seconds from the beginning of the video.
    time: float
    scene: str
    objects: list[str]
    activities: list[str]
    visible_text: list[str]
    context: str | None


@dataclass(frozen=True)
class Frame:
    label: str
    time: float
    # A JPEG.
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class Span:
    """A part of the sound, in seconds."""

    start: float
    end: float


@dataclass(frozen=True)
class Speech:
    """One piece of an answer, in seconds from the beginning of the sound sent."""

    start: float
    end: float
    text: str
    speaker: str | None = None
