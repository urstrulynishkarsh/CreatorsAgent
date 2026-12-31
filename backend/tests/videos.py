"""Small videos, and imitations of the services that hear and see them.

FFmpeg is real. The speech is a tone, which only our own code has to find.
"""

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from app.llm.services.llm_service import LLMService
from app.services.infrastructure import Infrastructure
from app.video.service import VideoService
from tests.llm import FakeProvider, llm_settings

needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="FFmpeg is not installed",
)

VISION = "vision-model"
SAID = "First we chop three onions very finely"
SEEN = "A kitchen with a cutting board"

DRAFT: dict[str, Any] = {
    "summary": [
        {"text": "Someone chops onions in a kitchen.", "evidence": ["a1", "v1"]},
        {"text": "The dish wins a prize.", "evidence": ["a99"]},
    ],
    "topics": [{"name": "Onions", "evidence": ["a1"]}],
    "category": {"name": "food", "evidence": ["v1", "a1"]},
    "key_moments": [
        {"title": "Chopping", "description": "The onions are cut.", "evidence": ["a1"]}
    ],
}
SEEN_ONLY = json.loads(json.dumps(DRAFT).replace('"a1"', '"v1"'))


def make_video(
    path: Path, *, seconds: float = 12, sound: str | None = "tone", size: str = "320x180"
) -> Path:
    """`sound` is a tone with a pause from 3 to 6 seconds, silence, or None."""
    arguments = ["-f", "lavfi", "-i", f"testsrc2=s={size}:r=10:d={seconds}"]
    if sound:
        volume = "0" if sound == "silence" else "if(between(t,3,6),0,1)"
        arguments += ["-f", "lavfi", "-i", f"sine=f=300:d={seconds}"]
        arguments += ["-af", f"volume='{volume}':eval=frame", "-c:a", "aac"]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *arguments, "-c:v", "mpeg4", "-f", "mp4", path],
        check=True,
    )
    return path


class FakeTranscription:
    """OpenAI's endpoint. Set `answer` or `status` to change what it returns."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.answer: dict[str, Any] = {"text": SAID}
        self.status = 200

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.status != 200:
            error = {"message": "PROVIDER DETAIL", "code": "x"}
            return httpx2.Response(self.status, json={"error": error})
        return httpx2.Response(200, json=self.answer)

    def field(self, name: str) -> str | None:
        found = re.search(
            rf'name="{re.escape(name)}"\r\n\r\n([^\r]*)'.encode(), self.requests[-1].content
        )
        return found and found[1].decode()


class FakeModels(FakeProvider):
    """Describes every picture, and answers other requests with a draft."""

    def __init__(self, draft: Any = None) -> None:
        super().__init__("openai")
        self.draft = draft or DRAFT
        self.vision_failure: httpx2.Response | None = None

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        if body["model"] != VISION:
            self.text = json.dumps(self.draft)
            return await super().__call__(request)
        self.requests.append(request)
        if self.vision_failure is not None:
            return self.vision_failure
        parts = body["messages"][-1]["content"]
        labels = [p["text"] for p in parts if re.fullmatch(r"v\d+", p.get("text", ""))]
        frames = [describe(label) for label in labels]
        return httpx2.Response(
            200, json=self._answer(json.dumps({"frames": frames}), last=True)
        )

    def of_model(self, model: str) -> list[dict[str, Any]]:
        bodies = [json.loads(request.content) for request in self.requests]
        return [body for body in bodies if body["model"] == model]


def describe(label: str, **values: Any) -> dict[str, Any]:
    return {
        "label": label,
        "is_unclear": False,
        "scene": SEEN,
        "objects": ["knife", "onion"],
        "activities": [],
        "visible_text": ["SOUP DAY"],
        "context": None,
    } | values


def video_settings(media: Path, **values: Any) -> Any:
    return llm_settings(
        "openai",
        **{
            "media_path": media,
            "vision_model": VISION,
            "transcription_model": "gpt-transcribe",
            "transcription_api_key": SecretStr("transcription-secret"),
        }
        | values,
    )


def video_service(
    media: Path, sound: Any, models: Any, **values: Any
) -> tuple[LLMService, Callable[[Infrastructure], VideoService]]:
    settings = video_settings(media, **values)

    def client(handler: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))

    llm = LLMService(settings, client=client(models))
    return llm, lambda infrastructure: VideoService(
        settings, infrastructure, llm, client=client(sound)
    )


async def in_pieces(data: bytes, size: int = 1000):
    for start in range(0, len(data), size):
        yield data[start : start + size]
