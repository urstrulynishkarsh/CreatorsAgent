"""Reads videos with FFprobe and FFmpeg.

The files come from strangers. So both programs may open only that one file, and only as
one of the containers that we accept: a playlist could make them read other files or
addresses. They do not see our environment, which has keys, and are stopped when they take
too long or produce too much. What they print is not logged, because it can quote the file.
"""

import asyncio
import json
import logging
import math
import re
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.video.exceptions import (
    InvalidVideoError,
    MediaToolError,
    VideoNotConfiguredError,
    VideoTypeError,
)
from app.video.schemas import Span, VideoInfo

logger = logging.getLogger(__name__)

# Protects the machine if many videos arrive at once. For each worker process.
MAX_PROCESSES = 2
MAX_PRINTED_BYTES = 8 * 1024 * 1024
# More than 8K. A small file can claim to have enormous pictures.
MAX_PIXELS = 8192 * 4320

SAFE_INPUT = ("-protocol_whitelist", "file", "-format_whitelist", "mov,matroska")
FFMPEG = ("-nostdin", "-hide_banner", "-nostats", "-threads", "2")
PROBED = (
    "format=duration"
    ":stream=codec_type,codec_name,width,height,avg_frame_rate"
    ":stream_disposition=attached_pic"
    ":stream_side_data=rotation"
)

# The longest side of a picture, which is enough for vision models.
PICTURE_PIXELS = 768
SAMPLE_RATE = 16_000

# In decibels. Digital silence is about -91.
SILENT_BELOW = -60.0
# How much quieter than the loudest moment a pause is.
PAUSE_BELOW_PEAK = 40.0
MIN_PAUSE_SECONDS = 0.4

MAX_VOLUME = re.compile(rb"max_volume: (-?[\d.]+) dB")
PAUSE = re.compile(rb"silence_(start|end): (-?[\d.]+)")


def detect_type(path: Path) -> str:
    """Return the MIME type by the content of the file, whatever the client says."""
    with path.open("rb") as file:
        start = file.read(64)
    if start[4:8] == b"ftyp":
        return "video/quicktime" if start[8:12] == b"qt  " else "video/mp4"
    if start.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm" if b"webm" in start else "video/x-matroska"
    raise VideoTypeError


class MediaTools:
    def __init__(self, timeout_seconds: float, max_duration_seconds: int) -> None:
        self._timeout = timeout_seconds
        self._max_duration = max_duration_seconds
        self._slots = asyncio.Semaphore(MAX_PROCESSES)

    @property
    def is_installed(self) -> bool:
        return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))

    async def probe(self, path: Path) -> VideoInfo:
        """Raise InvalidVideoError for files that are damaged or break a limit."""
        try:
            printed, _ = await self._run(
                "ffprobe", "-v", "error", *SAFE_INPUT, "-show_entries", PROBED,
                "-of", "json", _file(path),
            )  # fmt: skip
            info = _read_info(json.loads(printed))
        except (MediaToolError, ArithmeticError, LookupError, TypeError, ValueError):
            raise InvalidVideoError from None
        if info.duration_seconds > self._max_duration:
            raise InvalidVideoError(
                f"The video is too long. At most {self._max_duration // 60} minutes and"
                f" {self._max_duration % 60} seconds are allowed."
            )
        if info.width * info.height > MAX_PIXELS:
            raise InvalidVideoError("The pictures of the video are too large.")
        # A file can have a valid description of a video that is not there.
        if await self.take_picture(path, 0) is None:
            raise InvalidVideoError
        return info

    async def take_picture(self, path: Path, time: float) -> bytes | None:
        """Return the picture at this time as a small JPEG, or None if there is none.

        Jumping to each picture is exact, and much less work than decoding everything.
        """
        size = f"'min({PICTURE_PIXELS},iw)':'min({PICTURE_PIXELS},ih)'"
        try:
            picture, _ = await self._run(
                "ffmpeg", *FFMPEG, "-v", "error", *SAFE_INPUT,
                "-max_pixels", str(MAX_PIXELS), "-ss", f"{time:.3f}", "-i", _file(path),
                # V leaves out cover pictures.
                "-map", "0:V:0", "-frames:v", "1",
                "-vf", f"scale={size}:force_original_aspect_ratio=decrease",
                "-c:v", "mjpeg", "-q:v", "4", "-f", "image2pipe", "pipe:1",
            )  # fmt: skip
        except MediaToolError:
            return None
        return picture or None

    async def extract_sound(self, path: Path, target: Path) -> float | None:
        """Save the sound for speech recognition, and return its loudest volume in
        decibels, or None if it is only silence.

        Its times are those of the video, also if the sound begins later or has gaps.
        """
        _, log = await self._run(
            "ffmpeg", *FFMPEG, "-v", "info", *SAFE_INPUT, "-i", _file(path),
            "-map", "0:a:0", "-ac", "1",
            "-af", f"aresample={SAMPLE_RATE}:async=1:first_pts=0,volumedetect",
            "-t", str(self._max_duration), "-c:a", "flac", "-f", "flac", _file(target),
        )  # fmt: skip
        match = MAX_VOLUME.search(log)
        peak = float(match[1]) if match else -math.inf
        return peak if peak > SILENT_BELOW else None

    async def find_sound(self, sound: Path, peak: float, duration: float) -> list[Span]:
        """Return the parts between the pauses, in order."""
        noise = f"{peak - PAUSE_BELOW_PEAK:.1f}dB"
        _, log = await self._run(
            "ffmpeg", *FFMPEG, "-v", "info", "-i", _file(sound),
            "-af", f"silencedetect=noise={noise}:d={MIN_PAUSE_SECONDS}",
            "-f", "null", "-",
        )  # fmt: skip
        spans: list[Span] = []
        start: float | None = 0.0
        for kind, value in PAUSE.findall(log):
            time = min(max(float(value), 0.0), duration)
            if kind == b"end":
                start = time
            elif start is not None:
                spans.append(Span(start, time))
                start = None
        if start is not None:
            spans.append(Span(start, duration))
        return [span for span in spans if span.end > span.start]

    async def cut_sound(self, sound: Path, span: Span) -> bytes:
        """Return a part of the sound as an MP3."""
        data, _ = await self._run(
            "ffmpeg", *FFMPEG, "-v", "error", "-ss", f"{span.start:.3f}",
            "-t", f"{span.end - span.start:.3f}", "-i", _file(sound),
            "-c:a", "libmp3lame", "-b:a", "48k", "-f", "mp3", "pipe:1",
        )  # fmt: skip
        return data

    async def _run(self, program: str, *arguments: str) -> tuple[bytes, bytes]:
        """Return what the program wrote to its output and to its log."""
        path = shutil.which(program)
        if path is None:
            raise VideoNotConfiguredError
        async with self._slots:
            process = await asyncio.create_subprocess_exec(
                path,
                *arguments,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={},
            )
            reason = None
            try:
                async with asyncio.timeout(self._timeout):
                    # At the same time, because a full pipe would stop the program.
                    output, log = await asyncio.gather(
                        _read(process, process.stdout), _read(process, process.stderr)
                    )
                    await process.wait()
                if max(len(output), len(log)) > MAX_PRINTED_BYTES:
                    reason = "too much output"
                elif process.returncode != 0:
                    reason = "failed"
            except TimeoutError:
                reason = "timeout"
            finally:
                if process.returncode is None:
                    process.kill()
                    # wait() never returns while something is left in the pipes.
                    await asyncio.gather(
                        _read(process, process.stdout), _read(process, process.stderr)
                    )
                    await process.wait()
        if reason:
            logger.warning(
                "Media tool failed",
                extra={
                    "program": program,
                    "reason": reason,
                    "exit_code": process.returncode,
                },
            )
            raise MediaToolError
        return output, log


async def _read(process: asyncio.subprocess.Process, stream: asyncio.StreamReader) -> bytes:
    """Read to the end. Stops a program that writes too much, and forgets the rest."""
    data = bytearray()
    while piece := await stream.read(64 * 1024):
        if len(data) > MAX_PRINTED_BYTES:
            continue
        data += piece
        if len(data) > MAX_PRINTED_BYTES and process.returncode is None:
            process.kill()
    return bytes(data)


def _file(path: Path) -> str:
    # With the protocol, no name can be taken for an option or another protocol.
    return f"file:{path}"


def _read_info(data: dict[str, Any]) -> VideoInfo:
    streams = data["streams"]
    video = next(
        (
            stream
            for stream in streams
            if stream.get("codec_type") == "video"
            and not stream.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    if video is None:
        raise InvalidVideoError("The file has no pictures.")
    if "duration" not in data["format"]:
        # For example what browsers record. Without it, no limit could be checked.
        raise InvalidVideoError(
            "The file does not say how long the video is. Export it again as MP4."
        )
    duration = Decimal(data["format"]["duration"])
    if not duration.is_finite() or duration <= 0:
        raise ValueError
    width, height = int(video["width"]), int(video["height"])
    if width <= 0 or height <= 0:
        raise ValueError
    rotation = next(
        (item["rotation"] for item in video.get("side_data_list", []) if "rotation" in item),
        0,
    )
    if int(rotation) % 180:
        width, height = height, width
    frames, _, seconds = str(video.get("avg_frame_rate", "0/0")).partition("/")
    rate = float(frames) / float(seconds) if float(seconds or 0) else 0.0
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    return VideoInfo(
        duration_seconds=duration.quantize(Decimal("0.001")),
        width=width,
        height=height,
        frame_rate=round(rate, 3) or None,
        video_codec=video.get("codec_name"),
        # Some files have a codec that FFmpeg does not know.
        audio_codec=audio and audio.get("codec_name", "unknown"),
    )
