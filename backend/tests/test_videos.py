"""Uploaded videos without a database. FFmpeg is real, all services are imitated."""

import asyncio
import json
import logging
import os
import time
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.llm.exceptions import LLMModelNotAllowedError
from app.llm.schemas import Picture
from app.llm.services.llm_service import GenerationOptions
from app.models import ContentAsset
from app.schemas.video import Signal, SignalStatus, VideoDraft
from app.video import media, storage
from app.video.evidence import VideoFilter
from app.video.exceptions import (
    InvalidVideoError,
    MediaToolError,
    TranscriptionError,
    UploadInterruptedError,
    VideoConsentError,
    VideoStorageError,
    VideoTooLargeError,
    VideoTypeError,
)
from app.video.media import MediaTools, detect_type
from app.video.schemas import FrameObservation, Span, TranscriptSegment
from app.video.service import plan_frames
from app.video.storage import LocalStorage
from app.video.transcription import (
    PieceLimits,
    create_transcription_provider,
    plan_pieces,
)
from tests.llm import MODEL, SCHEMA, FakeProvider, llm_service
from tests.videos import (
    SAID,
    VISION,
    FakeModels,
    FakeTranscription,
    describe,
    in_pieces,
    make_video,
    needs_ffmpeg,
    video_service,
    video_settings,
)

HOSTS = ["api.openai.com"]


@pytest.fixture
def tools() -> MediaTools:
    return MediaTools(timeout_seconds=20, max_duration_seconds=60)


def make_asset(service: Any, file: Path, consent: list[str] = HOSTS) -> ContentAsset:
    """A stored video, without its row."""

    async def store() -> tuple[str, Any]:
        address, _ = await service.storage.receive(in_pieces(file.read_bytes()), 10**8)
        await service.storage.keep(address)
        info = await MediaTools(20, 600).probe(service.storage.path(address))
        return address, info

    address, info = asyncio.run(store())
    return ContentAsset(
        id=uuid.uuid4(),
        storage_uri=address,
        media_info=info.model_dump(mode="json"),
        duration_seconds=info.duration_seconds,
        consented_services=consent,
    )


# Storage


def test_files_are_stored_under_our_own_names_and_only_for_us(tmp_path: Path) -> None:
    store = LocalStorage(tmp_path / "media")
    address, size = asyncio.run(store.receive(in_pieces(b"x" * 2500), 2500))

    assert size == 2500
    assert not store.path(address).exists()
    asyncio.run(store.keep(address))
    assert store.path(address).read_bytes() == b"x" * 2500
    assert store.path(address).parent == (tmp_path / "media").resolve()
    assert store.path(address).stat().st_mode & 0o077 == 0
    assert (tmp_path / "media").stat().st_mode & 0o077 == 0

    asyncio.run(store.delete(address))
    asyncio.run(store.delete(address))  # Repeating it is no error.
    assert list((tmp_path / "media").iterdir()) == []


@pytest.mark.parametrize(
    "address",
    ["local:../../etc/passwd", "local:/etc/passwd", "/etc/passwd", "local:", "local:" + "a" * 32 + "\n", "s3://x"],
)
def test_an_address_cannot_lead_out_of_the_directory(tmp_path: Path, address: str) -> None:
    store = LocalStorage(tmp_path)
    with pytest.raises(VideoStorageError):
        store.path(address)
    with pytest.raises(VideoStorageError):
        asyncio.run(store.delete(address))


def test_uploads_that_fail_leave_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = LocalStorage(tmp_path)

    async def broken():
        yield b"x" * 100
        raise UploadInterruptedError

    async def stalled():
        yield b"x" * 100
        await asyncio.sleep(60)

    with pytest.raises(VideoTooLargeError):
        asyncio.run(store.receive(in_pieces(b"x" * 101, 10), 100))
    with pytest.raises(UploadInterruptedError):
        asyncio.run(store.receive(broken(), 1000))
    monkeypatch.setattr(storage, "STALL_SECONDS", 0.01)
    with pytest.raises(UploadInterruptedError):
        asyncio.run(store.receive(stalled(), 1000))
    assert list(tmp_path.iterdir()) == []


def test_only_old_unfinished_files_are_cleaned_up(tmp_path: Path) -> None:
    old = time.time() - storage.LEFTOVER_SECONDS - 60
    (tmp_path / "work-old").mkdir()
    (tmp_path / "work-old" / "sound.flac").write_bytes(b"x")
    (tmp_path / "work-new").mkdir()
    for name in ("a" * 32, "b" * 32 + ".part", "c" * 32 + ".part"):
        (tmp_path / name).write_bytes(b"x")
    for name in ("a" * 32, "b" * 32 + ".part", "work-old"):
        os.utime(tmp_path / name, (old, old))

    assert LocalStorage(tmp_path).remove_leftovers() == 2
    left = {path.name for path in tmp_path.iterdir()}
    assert left == {"a" * 32, "c" * 32 + ".part", "work-new"}
    assert LocalStorage(tmp_path / "missing").remove_leftovers() == 0


# FFmpeg


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        (b"\0\0\0\x20ftypisom", "video/mp4"),
        (b"\0\0\0\x14ftypqt  ", "video/quicktime"),
        (b"\x1a\x45\xdf\xa3\x9fB\x86\x81\x01B\x82\x84webm", "video/webm"),
        (b"\x1a\x45\xdf\xa3\x9fB\x82\x88matroska", "video/x-matroska"),
    ],
)
def test_types_are_recognized_by_content(tmp_path: Path, start: bytes, expected: str) -> None:
    (tmp_path / "file.exe").write_bytes(start + bytes(100))
    assert detect_type(tmp_path / "file.exe") == expected


@pytest.mark.parametrize("data", [b"", b"MZ", b"#EXTM3U\n/etc/passwd", b"\xff\xd8\xff\xe0", b"RIFF1234AVI "])
def test_other_types_are_refused(tmp_path: Path, data: bytes) -> None:
    (tmp_path / "video.mp4").write_bytes(data)
    with pytest.raises(VideoTypeError):
        detect_type(tmp_path / "video.mp4")


@needs_ffmpeg
def test_metadata_is_read(tmp_path: Path, tools: MediaTools) -> None:
    info = asyncio.run(tools.probe(make_video(tmp_path / "a b;$(x).mp4", seconds=2)))

    assert info.duration_seconds == Decimal("2.000")
    assert (info.width, info.height, info.frame_rate) == (320, 180, 10)
    assert (info.video_codec, info.audio_codec) == ("mpeg4", "aac")
    silent = asyncio.run(tools.probe(make_video(tmp_path / "b.mp4", seconds=1, sound=None)))
    assert silent.audio_codec is None


@needs_ffmpeg
def test_damaged_and_forbidden_files_are_refused(tmp_path: Path, tools: MediaTools) -> None:
    whole = make_video(tmp_path / "whole.mp4", seconds=2).read_bytes()
    index = whole.index(b"mdat") + 4
    size = int.from_bytes(whole[index - 8 : index - 4], "big") - 8
    files = {
        # The description of the video is at the end.
        "cut": whole[: len(whole) // 2],
        "noise": whole[:32] + os.urandom(5000),
        "no pictures": whole[:index] + bytes(size) + whole[index + size :],
        "playlist": b"#EXTM3U\n#EXTINF:1,\nfile:///etc/passwd\n#EXT-X-ENDLIST\n",
        # Would work if FFmpeg could open lists, which could name any file.
        "list": b"ffconcat version 1.0\nfile whole.mp4\nduration 2\n",
    }
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
        with pytest.raises(InvalidVideoError):
            asyncio.run(tools.probe(tmp_path / name))


@needs_ffmpeg
def test_videos_beyond_the_limits_are_refused(
    tmp_path: Path, tools: MediaTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = make_video(tmp_path / "a.mp4", seconds=2)
    with pytest.raises(InvalidVideoError, match="too long. At most 0 minutes and 1 "):
        asyncio.run(MediaTools(20, 1).probe(video))
    monkeypatch.setattr(media, "MAX_PIXELS", 320 * 180 - 1)
    with pytest.raises(InvalidVideoError, match="too large"):
        asyncio.run(tools.probe(video))


@needs_ffmpeg
def test_pictures_are_those_of_their_time(tmp_path: Path, tools: MediaTools) -> None:
    video = tmp_path / "colors.mp4"
    # Black for the first 5 seconds, then white.
    asyncio.run(
        tools._run(
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=1600x900:r=10:d=5",
            "-f", "lavfi", "-i", "color=white:s=1600x900:r=10:d=5",
            "-filter_complex", "concat=n=2", "-c:v", "mpeg4", "-g", "50", str(video),
        )  # fmt: skip
    )

    async def brightness(time: float) -> int:
        (tmp_path / "x.jpg").write_bytes(await tools.take_picture(video, time))
        pixel, _ = await tools._run(
            "ffmpeg", "-v", "error", "-i", str(tmp_path / "x.jpg"),
            "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
        )  # fmt: skip
        return pixel[0]

    async def main() -> None:
        assert await brightness(4.8) < 40
        assert await brightness(5.0) > 200
        size, _ = await tools._run(
            "ffprobe", "-v", "error", "-show_entries", "stream=width,height",
            "-of", "csv=p=0", str(tmp_path / "x.jpg"),
        )  # fmt: skip
        assert size.strip() == b"768,432"
        assert await tools.take_picture(video, 50) is None

    asyncio.run(main())


@needs_ffmpeg
def test_sound_is_split_at_pauses(tmp_path: Path, tools: MediaTools) -> None:
    async def main() -> None:
        sound = tmp_path / "sound.flac"
        peak = await tools.extract_sound(make_video(tmp_path / "a.mp4"), sound)
        first, second = await tools.find_sound(sound, peak, 12)
        assert first.start == 0
        assert [first.end, second.start, second.end] == pytest.approx([3, 6, 12], abs=0.2)
        assert (await tools.cut_sound(sound, first))[:3] in (b"ID3", b"\xff\xfb\x54")

        silent = make_video(tmp_path / "b.mp4", seconds=2, sound="silence")
        assert await tools.extract_sound(silent, sound) is None

    asyncio.run(main())


@needs_ffmpeg
def test_programs_are_stopped_and_do_not_see_our_keys(
    tmp_path: Path, tools: MediaTools, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    script = tmp_path / "ffmpeg"
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")

    def run(body: str, seconds: float = 5) -> bytes:
        script.write_text(f"#!/bin/sh\n{body}\n")
        script.chmod(0o700)
        return asyncio.run(MediaTools(seconds, 60)._run("ffmpeg"))[0]

    assert b"secret" not in run("/usr/bin/env")
    began = time.monotonic()
    with pytest.raises(MediaToolError):
        run("exec /bin/sleep 30", 0.3)
    with pytest.raises(MediaToolError):
        run("exec /bin/cat /dev/zero")
    with pytest.raises(MediaToolError):
        run("echo PRIVATE >&2; exit 1")
    assert time.monotonic() - began < 10
    assert "PRIVATE" not in caplog.text


# Transcription


def test_pieces_end_at_pauses_and_are_never_too_long() -> None:
    limits = PieceLimits(seconds=25, pause_seconds=2)
    sound = [Span(0, 10), Span(11, 20), Span(21, 30), Span(40, 41), Span(41.5, 100), Span(110, 110.1)]
    pieces = plan_pieces(sound, limits)

    assert pieces == [
        Span(0, 20), Span(21, 30), Span(40, 41), Span(41.5, 66.5), Span(66.5, 91.5), Span(91.5, 100),
    ]  # fmt: skip
    assert plan_pieces([], limits) == []


@needs_ffmpeg
def test_every_part_of_speech_has_its_time(tmp_path: Path) -> None:
    sound = FakeTranscription()
    sound.answer |= {"usage": {"type": "tokens", "input_tokens": 3, "output_tokens": 2, "total_tokens": 5}}
    service = video_service(tmp_path / "media", sound, FakeModels())[1](None)
    asset = make_asset(service, make_video(tmp_path / "a.mp4"))

    heard = asyncio.run(service.listen(asset))

    assert heard.status == SignalStatus.ANALYZED
    assert [item.label for item in heard.segments] == ["a1", "a2"]
    assert [t for i in heard.segments for t in (i.start, i.end)] == pytest.approx(
        [0, 3, 6, 12], abs=0.2
    )
    assert {item.text for item in heard.segments} == {SAID}
    assert (sound.field("model"), sound.field("response_format")) == ("gpt-transcribe", "json")
    assert sound.requests[0].headers["Authorization"] == "Bearer transcription-secret"
    [(prompt, record)] = heard.calls
    assert SAID not in prompt + record.model_dump_json()
    assert record.usage.total_tokens == 10
    # The work directory is gone.
    assert len(list((tmp_path / "media").iterdir())) == 1


def segment(start: float, end: float, text: str, **values: Any) -> dict[str, Any]:
    return {"id": 0, "start": start, "end": end, "text": text} | values


@needs_ffmpeg
def test_times_and_speakers_of_the_service_are_used(tmp_path: Path) -> None:
    sound = FakeTranscription()
    video = make_video(tmp_path / "a.mp4")

    def listen(format: str, *segments: dict[str, Any], **settings: Any) -> Any:
        sound.answer = {"text": "x", "segments": list(segments)}
        values = {"transcription_format": format} | settings
        service = video_service(tmp_path / "media", sound, FakeModels(), **values)[1](None)
        return asyncio.run(service.listen(make_asset(service, video)))

    imagined = {"no_speech_prob": 0.9, "avg_logprob": -1.4}
    heard = listen(
        "verbose_json",
        segment(0.5, 2, " Hello "),
        segment(2, 99, "there", no_speech_prob=0.9, avg_logprob=-0.2),
        segment(3, 6, "Thank you for watching!", **imagined),
        segment(6, 7, " "),
    )
    assert [(i.start, i.end, i.text) for i in heard.segments] == [
        (0.5, 2, "Hello"), (2, 12, "there"),
    ]  # fmt: skip
    assert not heard.has_speakers
    assert any("Speakers are not told apart" in text for text in heard.limitations)
    # Seconds and not tokens, so the usage is unknown.
    assert heard.calls[0][1].usage is None

    heard = listen("diarized_json", segment(0, 2, "Hi", speaker="A"), segment(7, 9, "Yes", speaker="B"))
    assert [item.speaker for item in heard.segments] == ["A", "B"]
    assert heard.has_speakers
    assert sound.field("chunking_strategy") == "auto"

    # A service that ignores the format gives no times, and none are made up.
    sound.answer = {"text": "x"}
    service = video_service(tmp_path / "m", sound, FakeModels(), transcription_format="verbose_json")[1](None)
    assert asyncio.run(service.listen(make_asset(service, video))).status == SignalStatus.FAILED


@needs_ffmpeg
@pytest.mark.parametrize(
    ("sound", "limitation"),
    [(None, "The video has no sound."), ("silence", "The sound of the video is silent.")],
)
def test_nothing_is_sent_without_sound(tmp_path: Path, sound: Any, limitation: str) -> None:
    fake = FakeTranscription()
    service = video_service(tmp_path / "media", fake, FakeModels())[1](None)
    asset = make_asset(service, make_video(tmp_path / "a.mp4", seconds=2, sound=sound))
    heard = asyncio.run(service.listen(asset))

    assert (heard.status, heard.limitations) == (SignalStatus.NOTHING_FOUND, [limitation])
    assert fake.requests == []


@needs_ffmpeg
def test_a_failed_transcription_is_part_of_the_result(tmp_path: Path, caplog: Any) -> None:
    fake = FakeTranscription()
    fake.status = 401
    service = video_service(tmp_path / "media", fake, FakeModels())[1](None)
    heard = asyncio.run(service.listen(make_asset(service, make_video(tmp_path / "a.mp4"))))

    assert heard.status == SignalStatus.FAILED
    assert heard.segments == [] and heard.calls == []
    assert "could not be transcribed: 2 of 2" in heard.limitations[0]
    assert "PROVIDER DETAIL" not in caplog.text + str(heard)


def test_temporary_failures_of_transcription_are_repeated(tmp_path: Path) -> None:
    replies = [500, 429, 200]

    async def flaky(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(replies.pop(0), json={"text": "Hi\x00"}, headers={"retry-after-ms": "1"})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(flaky))
    provider = create_transcription_provider(video_settings(tmp_path), client)
    assert asyncio.run(provider.transcribe(b"x", 2)).speech[0].text == "Hi"

    replies[:] = [500] * 3
    with pytest.raises(TranscriptionError):
        asyncio.run(provider.transcribe(b"x", 2))


def test_transcription_needs_a_model_and_outside_also_a_key(tmp_path: Path) -> None:
    def create(**values: Any) -> Any:
        return create_transcription_provider(
            video_settings(tmp_path, transcription_api_key="", **values), httpx2.AsyncClient()
        )

    assert create(transcription_model="") is None
    assert create() is None
    local = create(transcription_base_url="http://localhost:9000/v1")
    assert local.external_host is None


# Pictures


def test_pictures_are_spread_over_the_whole_video() -> None:
    assert plan_frames(12, 5, 60) == ([0, 5, 10], 5)
    times, interval = plan_frames(1800, 5, 60)
    assert (len(times), times[-1], interval) == (60, 1770, 30)
    assert plan_frames(0.4, 5, 60)[0] == [0]
    assert plan_frames(100, 1, 1)[0] == [0]


@needs_ffmpeg
def test_every_picture_is_described_with_its_time(tmp_path: Path, caplog: Any) -> None:
    models = FakeModels()
    llm, create = video_service(
        tmp_path / "media", FakeTranscription(), models, video_frames_per_request=2
    )
    service = create(None)
    asset = make_asset(service, make_video(tmp_path / "a.mp4"))
    caplog.set_level(logging.DEBUG)
    seen = asyncio.run(service.look(asset, uuid.uuid4()))

    assert seen.status == SignalStatus.ANALYZED
    assert [(item.label, item.time) for item in seen.frames] == [("v1", 0), ("v2", 5), ("v3", 10)]
    assert seen.frames[0].objects == ["knife", "onion"]
    assert len(models.of_model(VISION)) == len(seen.calls) == 2
    parts = models.of_model(VISION)[0]["messages"][-1]["content"]
    assert [part["type"] for part in parts] == ["text", "image_url"] * 2 + ["text"]
    assert "base64" not in caplog.text + "".join(prompt for prompt, _ in seen.calls)


@needs_ffmpeg
def test_unusable_descriptions_are_left_out(tmp_path: Path) -> None:
    models = FakeModels()
    answers = [
        {"frames": [describe("v2", is_unclear=True), describe("v9"), describe("v1"), describe("v1", scene="Second")]},
        {"frames": "nonsense"},
    ]
    models.replies = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=models._answer(json.dumps(answers.pop(0)), last=True))

    service = video_service(
        tmp_path / "media", FakeTranscription(), handler, video_frames_per_request=2
    )[1](None)
    seen = asyncio.run(service.look(make_asset(service, make_video(tmp_path / "a.mp4")), uuid.uuid4()))

    assert seen.status == SignalStatus.PARTLY_ANALYZED
    assert [item.label for item in seen.frames] == ["v1"]
    assert seen.frames[0].scene != "Second"
    assert any(text.startswith("Pictures that could not be analyzed: 1.") for text in seen.limitations)
    assert "Pictures that show nothing clearly: 1." in seen.limitations


@needs_ffmpeg
def test_a_model_that_refuses_pictures_is_asked_only_once(tmp_path: Path) -> None:
    models = FakeModels()
    models.vision_failure = httpx2.Response(400, json={"error": {"message": "PROVIDER DETAIL"}})
    service = video_service(tmp_path / "media", FakeTranscription(), models, video_frames_per_request=1)[1](None)
    seen = asyncio.run(service.look(make_asset(service, make_video(tmp_path / "a.mp4")), uuid.uuid4()))

    assert (seen.status, seen.frames) == (SignalStatus.FAILED, [])
    assert len(models.requests) == 1
    assert "PROVIDER DETAIL" not in str(seen)


@pytest.mark.parametrize("name", ["openai", "gemini", "ollama"])
def test_all_providers_send_pictures(name: str) -> None:
    fake = FakeProvider(name)
    fake.text = '{"title": "x"}'
    service = llm_service(name, fake, vision_model=VISION)
    pictures = [Picture(label=f"v{n}", mime_type="image/jpeg", data=bytes([n])) for n in (1, 2)]

    async def ask(model: str, **values: Any) -> Any:
        return await service.generate_json("Look", SCHEMA, GenerationOptions(model=model), **values)

    asyncio.run(ask(VISION, pictures=pictures))
    body = json.dumps(fake.body)
    # In order, and before the text.
    places = [body.index("AQ=="), body.index("Ag==")]
    assert places == sorted(places)
    if name != "ollama":
        assert body.index('"v1"') < places[0] < body.index('"v2"') < places[1] < body.index("Look")

    # Clients cannot use the model for pictures through the other endpoints.
    assert not service.is_allowed(VISION)
    with pytest.raises(LLMModelNotAllowedError):
        asyncio.run(ask(VISION))
    asyncio.run(ask(MODEL))
    assert "AQ==" not in json.dumps(fake.body)


# Consent


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({}, ["api.openai.com"]),
        ({"openai_base_url": "https://llm.example/v1"}, ["api.openai.com", "llm.example"]),
        ({"llm_provider": "gemini", "transcription_model": ""}, ["generativelanguage.googleapis.com"]),
        ({"llm_provider": "ollama", "ollama_base_url": "http://localhost:1", "transcription_model": ""}, []),
        (
            {"llm_provider": "ollama", "ollama_base_url": "http://localhost:1", "transcription_model": "", "vision_model": "big:cloud"},
            ["ollama.com"],
        ),
        (
            {"llm_provider": "ollama", "ollama_base_url": "http://192.168.0.9:1", "transcription_base_url": "http://127.0.0.1:9/v1"},
            ["192.168.0.9"],
        ),
    ],
)
def test_it_is_known_where_videos_go(tmp_path: Path, settings: dict[str, Any], expected: list[str]) -> None:
    service = video_service(tmp_path, FakeTranscription(), FakeModels(), **settings)[1](None)
    assert service.external_services == expected
    assert service.options.external_services == expected


@needs_ffmpeg
def test_nothing_leaves_this_machine_without_consent(tmp_path: Path) -> None:
    sound, models = FakeTranscription(), FakeModels()
    service = video_service(
        tmp_path / "media", sound, models, openai_base_url="https://llm.example/v1"
    )[1](None)
    # The creator agreed before the operator chose another service.
    asset = make_asset(service, make_video(tmp_path / "a.mp4", seconds=2), HOSTS)

    for work in (service.listen(asset), service.look(asset, uuid.uuid4())):
        with pytest.raises(VideoConsentError, match="llm.example"):
            asyncio.run(work)
    assert sound.requests == models.requests == []


def test_transcription_must_be_encrypted_outside_this_machine() -> None:
    with pytest.raises(ValidationError, match="TRANSCRIPTION_BASE_URL"):
        Settings(_env_file=None, transcription_base_url="http://example.com/v1")


# Evidence

SEGMENTS = [
    TranscriptSegment(label="a1", start=0, end=4, text="Today we’re making soup, at 2:30 sharp."),
    TranscriptSegment(label="a2", start=300, end=310, text="It tastes great!"),
]
FRAMES = [
    FrameObservation(label="v1", time=5, scene="x", objects=[], activities=[], visible_text=["SOUP DAY IS HERE"], context=None)
]


def check(field: str, *items: dict[str, Any]) -> tuple[list[Any], list[str]]:
    empty = {"summary": [], "topics": [], "category": {"name": "food", "evidence": []}, "key_moments": []}
    checked = VideoFilter(SEGMENTS, FRAMES)
    draft = VideoDraft.model_validate(empty | {field: list(items)})
    return getattr(checked, field)(draft), checked.limitations


@pytest.mark.parametrize(
    ("text", "evidence", "is_kept"),
    [
        ("Someone makes soup.", ["a1", "a1", "a7"], True),
        ("Someone makes soup.", ["a7"], False),
        ("Someone makes soup.", [], False),
        (" ", ["a1"], False),
        ('They say "today we\'re making SOUP".', ["a1"], True),
        ("A sign says “Soup day is here”.", ["v1"], True),
        ('They say "this is the best soup ever".', ["a1"], False),
        ("Dinner is at 2:30.", ["a1"], True),
        ("At 1:15, they stir.", ["a1"], False),
        ("See https://example.com", ["a1"], False),
    ],
)
def test_statements_need_real_observations(text: str, evidence: list[str], is_kept: bool) -> None:
    kept, limitations = check("summary", {"text": text, "evidence": evidence})
    assert bool(kept) == is_kept
    assert bool(limitations) != is_kept
    if kept:
        assert set(kept[0].evidence) <= {"a1", "v1"} and len(kept[0].evidence) == 1


def test_times_and_signals_come_from_the_evidence() -> None:
    def moment(title: str, *evidence: str) -> dict[str, Any]:
        return {"title": title, "description": "x", "evidence": list(evidence)}

    kept, limitations = check(
        "key_moments", moment("End", "a2"), moment("Both", "v1", "a1"), moment("All", "a1", "a2")
    )
    assert [(m.title, m.start, m.end) for m in kept] == [("Both", 0, 5), ("End", 300, 310)]
    assert kept[0].signals == [Signal.SPEECH, Signal.PICTURES]
    assert kept[1].signals == [Signal.SPEECH]
    assert "too far apart: 1" in limitations[0]


# Endpoints


def test_every_endpoint_needs_a_login(client: TestClient) -> None:
    from app.dependencies import get_session, get_videos
    from app.config import get_settings
    from app.main import app
    from tests.llm import llm_settings

    app.dependency_overrides |= {
        get_session: lambda: SimpleNamespace(),
        get_settings: lambda: llm_settings("ollama"),
        get_videos: lambda: None,
    }
    url = f"/api/v1/videos/{uuid.uuid4()}"
    try:
        for method, path in (
            ("GET", "/api/v1/videos/options"),
            ("GET", "/api/v1/videos"),
            ("POST", "/api/v1/videos?platform=youtube"),
            ("GET", url),
            ("DELETE", url),
            ("GET", f"{url}/analysis"),
        ):
            assert client.request(method, path).status_code == 401, path
        # Before anything of the file is read.
        assert client.post("/api/v1/videos?platform=youtube", content=b"x").status_code == 401
    finally:
        app.dependency_overrides.clear()
