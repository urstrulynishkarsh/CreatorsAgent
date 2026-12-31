"""Speech recognition.

OpenAI's model for files says nothing about times. So the sound is cut at its pauses into
short pieces, and the times of a piece are those of its text. This works with every
service. One that reports times itself gets longer pieces.
"""

import logging
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, ClassVar
from urllib.parse import urlsplit

import httpx2
import openai

from app.config import LOCAL_HOSTS, Settings
from app.llm.schemas import LLMResponse, TokenUsage
from app.video.exceptions import TranscriptionError
from app.video.schemas import Span, Speech

logger = logging.getLogger(__name__)

# The SDK waits a little longer every time.
MAX_RETRIES = 2
# Shorter noises are not speech, and services refuse them.
MIN_PIECE_SECONDS = 0.3
# Whisper's own rule for sounds in which it only imagines speech.
MAX_NO_SPEECH = 0.6
MIN_LOG_PROBABILITY = -1.0


@dataclass(frozen=True)
class PieceLimits:
    seconds: float
    # A longer pause always ends a piece, so that silence is not sent.
    pause_seconds: float


@dataclass(frozen=True)
class SpeechAnswer:
    speech: list[Speech]
    # The usual record of a model call, without the text.
    response: LLMResponse


class TranscriptionProvider(ABC):
    """Subclasses only translate between our schemas and one service's API."""

    name: ClassVar[str]
    model: str
    pieces: PieceLimits
    # Whether it tells speakers apart. Their names are only valid within one piece.
    has_speakers: bool = False

    @property
    @abstractmethod
    def external_host(self) -> str | None:
        """Where the sound goes, or None if it stays on this machine."""

    @abstractmethod
    async def transcribe(self, mp3: bytes, seconds: float) -> SpeechAnswer:
        """Raise TranscriptionError if the service fails."""


class OpenAITranscriptionProvider(TranscriptionProvider):
    """OpenAI, and servers with the same API, such as those for Whisper."""

    name = "openai"

    def __init__(self, settings: Settings, client: httpx2.AsyncClient) -> None:
        self.model = settings.transcription_model
        self._format = settings.transcription_format
        self.has_speakers = self._format == "diarized_json"
        self.pieces = {
            "json": PieceLimits(seconds=25, pause_seconds=2),
            "verbose_json": PieceLimits(seconds=600, pause_seconds=30),
            "diarized_json": PieceLimits(seconds=1200, pause_seconds=1200),
        }[self._format]
        self._host = urlsplit(settings.transcription_base_url).hostname
        self._client = openai.AsyncOpenAI(
            # The SDK insists on a key, which servers on this machine do not need.
            api_key=settings.transcription_api_key.get_secret_value() or "none",
            base_url=settings.transcription_base_url,
            http_client=client,
            timeout=settings.transcription_timeout_seconds,
            max_retries=MAX_RETRIES,
        )

    @property
    def external_host(self) -> str | None:
        return None if self._host in LOCAL_HOSTS else self._host

    async def transcribe(self, mp3: bytes, seconds: float) -> SpeechAnswer:
        options: dict[str, Any] = {}
        if self._format == "verbose_json":
            options["timestamp_granularities"] = ["segment"]
        elif self._format == "diarized_json":
            options["chunking_strategy"] = "auto"
        started = time.perf_counter()
        try:
            answer = await self._client.audio.transcriptions.create(
                file=("sound.mp3", mp3, "audio/mpeg"),
                model=self.model,
                response_format=self._format,
                **options,
            )
            speech = self._read(answer, seconds)
            usage = _usage(getattr(answer, "usage", None))
        except (
            openai.OpenAIError,
            AttributeError,
            LookupError,
            TypeError,
            ValueError,
        ) as error:
            # Without the text of the error, which can quote the answer.
            logger.warning(
                "Transcription failed",
                extra={
                    "model": self.model,
                    "error": type(error).__name__,
                    "provider_status": getattr(error, "status_code", None),
                },
            )
            raise TranscriptionError from None
        response = LLMResponse(
            text="",
            provider=self.name,
            model=self.model,
            usage=usage,
            duration_ms=round((time.perf_counter() - started) * 1000),
            finish_reason=None,
            request_id=uuid.uuid4().hex,
            provider_request_id=None,
        )
        return SpeechAnswer(speech, response)

    def _read(self, answer: Any, seconds: float) -> list[Speech]:
        if self._format == "json":
            found = [Speech(0, seconds, answer.text)]
        else:
            # Null would mean that the service ignored the format.
            found = [
                Speech(
                    # Models sometimes report times after the end.
                    start=min(max(float(item.start), 0), seconds),
                    end=min(max(float(item.end), 0), seconds),
                    text=item.text,
                    speaker=getattr(item, "speaker", None) if self.has_speakers else None,
                )
                for item in list(answer.segments)
                if not _is_imagined(item)
            ]
        return [
            Speech(item.start, max(item.start, item.end), text, item.speaker)
            for item in found
            if (text := " ".join(item.text.replace("\x00", "").split()))
        ]


def create_transcription_provider(
    settings: Settings, client: httpx2.AsyncClient
) -> TranscriptionProvider | None:
    """Return None if transcription is not set up. Add other providers here."""
    if not settings.transcription_model:
        return None
    provider = OpenAITranscriptionProvider(settings, client)
    if provider.external_host and not settings.transcription_api_key.get_secret_value():
        logger.warning(
            "Transcription is unavailable",
            extra={"reason": "TRANSCRIPTION_API_KEY is not set"},
        )
        return None
    return provider


def plan_pieces(sound: Sequence[Span], limits: PieceLimits) -> list[Span]:
    """Join the parts between pauses into pieces, and cut only what is too long."""
    pieces: list[Span] = []
    for span in sound:
        last = pieces[-1] if pieces else None
        if (
            last is not None
            and span.start - last.end < limits.pause_seconds
            and span.end - last.start <= limits.seconds
        ):
            pieces[-1] = Span(last.start, span.end)
            continue
        start = span.start
        while span.end - start > limits.seconds:
            pieces.append(Span(start, start + limits.seconds))
            start += limits.seconds
        pieces.append(Span(start, span.end))
    return [piece for piece in pieces if piece.end - piece.start >= MIN_PIECE_SECONDS]


def join_records(responses: Sequence[LLMResponse]) -> LLMResponse:
    """One record for all pieces. The usage is unknown if that of any piece is."""
    usages = [response.usage for response in responses]
    usage = None
    if None not in usages:
        usage = TokenUsage(
            input_tokens=sum(item.input_tokens for item in usages),
            output_tokens=sum(item.output_tokens for item in usages),
            total_tokens=sum(item.total_tokens for item in usages),
        )
    return responses[0].model_copy(
        update={
            "usage": usage,
            "duration_ms": sum(response.duration_ms for response in responses),
        }
    )


def _is_imagined(segment: Any) -> bool:
    no_speech = getattr(segment, "no_speech_prob", None)
    probability = getattr(segment, "avg_logprob", None)
    return (
        no_speech is not None
        and probability is not None
        and no_speech > MAX_NO_SPEECH
        and probability < MIN_LOG_PROBABILITY
    )


def _usage(usage: Any) -> TokenUsage | None:
    """Some services count seconds instead of tokens. Then the tokens are unknown."""
    if getattr(usage, "type", None) != "tokens":
        return None
    return TokenUsage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        total_tokens=usage.total_tokens,
    )
