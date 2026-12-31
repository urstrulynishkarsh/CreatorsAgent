"""The one way to store videos, and to have them heard and seen.

Nothing of a video leaves this machine before the creator agreed to where it goes: see
`check_consent`.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

import httpx2
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.llm.exceptions import LLMError, LLMInvalidOutputError
from app.llm.schemas import LLMResponse
from app.llm.services.llm_service import LLMService
from app.models import ContentAsset
from app.models.enums import Platform
from app.schemas.video import SignalStatus, VideoOptions
from app.services import videos
from app.services.infrastructure import Infrastructure
from app.services.rate_limit import (
    RateLimit,
    RateLimitExceededError,
    RateLimitUnavailableError,
    count_attempt,
)
from app.video.exceptions import (
    MediaToolError,
    TranscriptionError,
    VideoConsentError,
    VideoLimitError,
    VideoNotConfiguredError,
    VideoNotFoundError,
    VideoTooLargeError,
    VideoUnavailableError,
)
from app.video.media import MediaTools, detect_type
from app.video.schemas import (
    Frame,
    FrameObservation,
    Span,
    TranscriptSegment,
    VideoInfo,
)
from app.video.storage import LocalStorage
from app.video.transcription import (
    SpeechAnswer,
    TranscriptionProvider,
    create_transcription_provider,
    join_records,
    plan_pieces,
)
from app.video.vision import VisionProvider, create_vision_provider

logger = logging.getLogger(__name__)

MEGABYTE = 1024 * 1024
MIME_TYPES = ["video/mp4", "video/quicktime", "video/webm", "video/x-matroska"]

ANALYSES_PER_DAY = RateLimit("video-day", attempts=20, window_seconds=24 * 60 * 60)
# At the same time, for one video.
TRANSCRIPTION_REQUESTS = 4
CLEANUP_SECONDS = 60 * 60.0
CONNECT_TIMEOUT_SECONDS = 5.0


@dataclass
class Heard:
    status: SignalStatus
    segments: list[TranscriptSegment] = field(default_factory=list)
    has_speakers: bool = False
    limitations: list[str] = field(default_factory=list)
    # The prompt to record, and the answer, for AgentContext.record_llm_call.
    calls: list[tuple[str, LLMResponse]] = field(default_factory=list)


@dataclass
class Seen:
    status: SignalStatus
    frames: list[FrameObservation] = field(default_factory=list)
    interval_seconds: float | None = None
    limitations: list[str] = field(default_factory=list)
    calls: list[tuple[str, LLMResponse]] = field(default_factory=list)


class VideoService:
    """Create one for the application's lifetime, since it keeps connections open."""

    def __init__(
        self,
        settings: Settings,
        infrastructure: Infrastructure,
        llm: LLMService,
        client: httpx2.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._infrastructure = infrastructure
        self._llm = llm
        # Redirects are not followed, so requests reach only the configured server.
        self._client = client or httpx2.AsyncClient(
            timeout=httpx2.Timeout(None, connect=CONNECT_TIMEOUT_SECONDS)
        )
        self.storage = LocalStorage(settings.media_path)
        self._tools = MediaTools(
            settings.video_process_timeout_seconds, settings.video_max_duration_seconds
        )
        self._transcription: TranscriptionProvider | None = (
            create_transcription_provider(settings, self._client)
        )
        self._vision: VisionProvider | None = create_vision_provider(settings, llm)
        if not self._tools.is_installed:
            logger.warning("FFmpeg is not installed, so videos cannot be uploaded")

    async def close(self) -> None:
        await self._client.aclose()

    @property
    def transcription_model(self) -> str | None:
        return self._transcription and self._transcription.model

    @property
    def vision_model(self) -> str | None:
        return self._vision and self._vision.model

    @property
    def options(self) -> VideoOptions:
        return VideoOptions(
            mime_types=MIME_TYPES,
            max_upload_bytes=self._settings.video_max_upload_mb * MEGABYTE,
            max_total_bytes=self._settings.video_max_total_mb * MEGABYTE,
            max_duration_seconds=self._settings.video_max_duration_seconds,
            analyzes_speech=self._transcription is not None,
            analyzes_pictures=self._vision is not None,
            external_services=self.external_services,
        )

    # Consent

    @property
    def external_services(self) -> list[str]:
        """The hosts outside this machine that an analysis sends anything to."""
        hosts = {
            # It reads the transcript and the descriptions of the pictures.
            self._llm.external_host(self._llm.default_model or ""),
            self._transcription and self._transcription.external_host,
            self._vision and self._vision.external_host,
        }
        return sorted(host for host in hosts if host)

    def check_consent(self, asset: ContentAsset) -> None:
        """Compares the hosts, so a new one in the settings needs a new agreement."""
        missing = set(self.external_services) - set(asset.consented_services)
        if missing:
            raise VideoConsentError(sorted(missing))

    # Files

    async def upload(
        self,
        profile_id: UUID,
        pieces: AsyncIterator[bytes],
        *,
        platform: Platform,
        title: str | None,
        announced_bytes: int | None,
    ) -> ContentAsset:
        """Save a video once it is complete and was checked."""
        if not self._tools.is_installed:
            raise VideoNotConfiguredError
        max_bytes = self._settings.video_max_upload_mb * MEGABYTE
        async with self._infrastructure.session_factory() as session:
            used = await videos.used_bytes(session, profile_id)
        left = self._settings.video_max_total_mb * MEGABYTE - used
        if left <= 0 or (announced_bytes or 0) > left:
            raise VideoTooLargeError(
                "There is not enough space left for this video. Delete others first."
            )
        max_bytes = min(max_bytes, left)
        if (announced_bytes or 0) > max_bytes:
            raise VideoTooLargeError  # Before it is sent in vain.
        address, size = await self.storage.receive(pieces, max_bytes)
        asset: ContentAsset | None = None
        try:
            path = self.storage.unfinished_path(address)
            mime_type = await asyncio.to_thread(detect_type, path)
            info = await self._tools.probe(path)
            async with self._infrastructure.session_factory() as session:
                asset = await videos.create_video(
                    session,
                    profile_id,
                    platform=platform,
                    title=title,
                    address=address,
                    mime_type=mime_type,
                    size_bytes=size,
                    info=info,
                )
            # After the row, so that there is never a file that nobody can find.
            await self.storage.keep(address)
        except BaseException as error:
            if asset is not None:
                async with self._infrastructure.session_factory() as session:
                    await videos.delete_video(session, self.storage, profile_id, asset.id)
            else:
                await self.storage.delete(address)
            if isinstance(error, IntegrityError):  # The profile was just deleted.
                raise VideoNotFoundError("Create a creator profile first.") from None
            raise
        logger.info(
            "Video uploaded",
            extra={"asset_id": asset.id, "size_bytes": size, "mime_type": mime_type},
        )
        return asset

    # Analysis

    async def reserve(self, user_id: UUID) -> None:
        """Count one analysis of the creator. Call this before any work."""
        if not self._tools.is_installed or not (self._transcription or self._vision):
            raise VideoNotConfiguredError
        try:
            await count_attempt(
                self._infrastructure.redis, ANALYSES_PER_DAY, str(user_id)
            )
        except RateLimitExceededError:
            raise VideoLimitError from None
        except RateLimitUnavailableError as error:
            raise VideoUnavailableError from error

    def find_file(self, asset: ContentAsset) -> Path:
        path = self.storage.path(asset.storage_uri)
        if not path.is_file():
            raise VideoNotFoundError("The file of the video is missing.")
        return path

    async def listen(self, asset: ContentAsset) -> Heard:
        """Return what is said in the video. Failures are part of the result."""
        self.check_consent(asset)
        provider = self._transcription
        info = VideoInfo.model_validate(asset.media_info)
        if provider is None:
            return Heard(
                SignalStatus.NOT_CONFIGURED,
                limitations=["Speech is not included, because it is not set up."],
            )
        if info.audio_codec is None:
            return Heard(
                SignalStatus.NOTHING_FOUND, limitations=["The video has no sound."]
            )
        with self.storage.work_directory() as directory:
            sound = directory / "sound.flac"
            try:
                peak = await self._tools.extract_sound(self.find_file(asset), sound)
                if peak is None:
                    return Heard(
                        SignalStatus.NOTHING_FOUND,
                        limitations=["The sound of the video is silent."],
                    )
                spans = await self._tools.find_sound(
                    sound, peak, float(info.duration_seconds)
                )
            except MediaToolError:
                return Heard(
                    SignalStatus.FAILED,
                    limitations=["The sound of the video could not be read."],
                )
            pieces = plan_pieces(spans, provider.pieces)
            answers = await self._transcribe(provider, sound, pieces)
        return _heard(provider, asset.id, pieces, answers)

    async def _transcribe(
        self, provider: TranscriptionProvider, sound: Path, pieces: list[Span]
    ) -> list[SpeechAnswer | None]:
        """Return None for pieces that failed. After a failure, no new ones are sent."""
        slots = asyncio.Semaphore(TRANSCRIPTION_REQUESTS)
        has_failed = False

        async def one(piece: Span) -> SpeechAnswer | None:
            nonlocal has_failed
            async with slots:
                if has_failed:
                    return None
                try:
                    mp3 = await self._tools.cut_sound(sound, piece)
                    return await provider.transcribe(mp3, piece.end - piece.start)
                except (MediaToolError, TranscriptionError):
                    has_failed = True
                    return None

        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(one(piece)) for piece in pieces]
        return [task.result() for task in tasks]

    async def look(self, asset: ContentAsset, user_id: UUID) -> Seen:
        """Return what single pictures show. Failures are part of the result."""
        self.check_consent(asset)
        if self._vision is None:
            return Seen(
                SignalStatus.NOT_CONFIGURED,
                limitations=["Pictures are not included, because no model is set up."],
            )
        path = self.find_file(asset)
        times, interval = plan_frames(
            float(VideoInfo.model_validate(asset.media_info).duration_seconds),
            self._settings.video_frame_interval_seconds,
            self._settings.video_max_frames,
        )
        seen = Seen(SignalStatus.FAILED, interval_seconds=interval)
        frames: list[Frame] = []
        for time in times:
            if data := await self._tools.take_picture(path, time):
                frames.append(Frame(f"v{len(frames) + 1}", time, data))
        size = self._settings.video_frames_per_request
        unanswered = 0
        failure: LLMError | None = None
        for start in range(0, len(frames), size):
            batch = frames[start : start + size]
            try:
                answer = await self._vision.describe(batch, user_id)
            except LLMInvalidOutputError as error:
                failure = error  # Others can still work.
                unanswered += len(batch)
                continue
            except LLMError as error:
                failure = error
                unanswered += len(frames) - start
                break
            seen.frames += answer.observations
            seen.calls.append((answer.prompt, answer.response))
        unread = len(times) - len(frames)
        unclear = len(frames) - unanswered - len(seen.frames)
        if unread:
            seen.limitations.append(f"Pictures that could not be read: {unread}.")
        if failure is not None:
            seen.limitations.append(
                f"Pictures that could not be analyzed: {unanswered}. {failure.message}"
            )
        if unclear:
            seen.limitations.append(f"Pictures that show nothing clearly: {unclear}.")
        if seen.frames:
            is_whole = not unread and failure is None
            seen.status = (
                SignalStatus.ANALYZED if is_whole else SignalStatus.PARTLY_ANALYZED
            )
            seen.limitations.append(
                f"One picture about every {interval:g} seconds was looked at. What"
                " happens in between can be missing."
            )
        elif frames and failure is None:
            seen.status = SignalStatus.NOTHING_FOUND
        return seen

    async def clean_regularly(self) -> None:
        """Runs until it is cancelled. Several workers can do this at once."""
        while True:
            await asyncio.sleep(CLEANUP_SECONDS)
            try:
                removed = await asyncio.to_thread(self.storage.remove_leftovers)
                if removed:
                    logger.info("Unfinished files removed", extra={"files": removed})
            except Exception as error:  # The next time may work.
                logger.error(
                    "Unfinished files were not removed",
                    extra={"error": type(error).__name__},
                )


def plan_frames(
    duration: float, interval: float, max_frames: int
) -> tuple[list[float], float]:
    """Return the times of the pictures, spread over the whole video, and their distance."""
    interval = max(interval, duration / max_frames)
    times = []
    while len(times) < max_frames and (time := len(times) * interval) < duration:
        times.append(round(time, 3))
    return times, round(interval, 3)


def _heard(
    provider: TranscriptionProvider,
    asset_id: UUID,
    pieces: Sequence[Span],
    answers: Sequence[SpeechAnswer | None],
) -> Heard:
    segments: list[TranscriptSegment] = []
    for piece, answer in zip(pieces, answers, strict=True):
        for speech in answer.speech if answer else []:
            segments.append(
                TranscriptSegment(
                    label=f"a{len(segments) + 1}",
                    start=round(piece.start + speech.start, 2),
                    end=round(piece.start + speech.end, 2),
                    text=speech.text,
                    # "A" of one piece can be someone else in the next one.
                    speaker=speech.speaker if len(pieces) == 1 else None,
                )
            )
    records = [answer.response for answer in answers if answer]
    failed = answers.count(None)
    heard = Heard(
        SignalStatus.ANALYZED,
        segments,
        has_speakers=bool(segments) and all(s.speaker for s in segments),
    )
    if records:
        prompt = f"The sound of video {asset_id}, in {len(records)} parts"
        heard.calls.append((prompt, join_records(records)))
    if failed:
        heard.status = SignalStatus.PARTLY_ANALYZED if segments else SignalStatus.FAILED
        heard.limitations.append(
            f"Parts of the sound that could not be transcribed: {failed} of"
            f" {len(answers)}."
        )
    elif not segments:
        heard.status = SignalStatus.NOTHING_FOUND
        heard.limitations.append("No speech was recognized in the video.")
    if segments and not heard.has_speakers:
        heard.limitations.append(
            "Speakers are not told apart, because the transcription does not do that"
            + (" reliably for a video of this length." if provider.has_speakers else ".")
        )
    return heard
