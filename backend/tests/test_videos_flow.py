"""Videos from the upload to the analysis, in the real application.

FFmpeg and PostgreSQL are real. The services that hear and see are imitated. Skipped
unless RUN_POSTGRES_TESTS=1.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update

from app import main
from app.agents.orchestration.checkpoint import TABLES
from app.agents.video_intelligence import VideoIntelligenceAgent
from app.config import Settings
from app.models import (
    AgentRun,
    ContentAsset,
    ContentItem,
    CreatorProfile,
    VideoAnalysis,
)
from app.models.enums import RunStatus
from app.schemas.workflows import WorkflowRequest
from app.services import videos
from app.services.agent_runs import LeaseLostError
from app.video.exceptions import VideoNotFoundError
from tests.conftest import FakeRedis
from tests.llm import MODEL
from tests.postgres import needs_postgres, run
from tests.test_workflows_api import follow, log_in_for_real
from tests.videos import (
    DRAFT,
    SAID,
    SEEN,
    SEEN_ONLY,
    VISION,
    FakeModels,
    FakeTranscription,
    make_video,
    needs_ffmpeg,
    video_service,
)
from tests.workflow_app import running_app

pytestmark = [needs_postgres, needs_ffmpeg]

URL = "/api/v1/videos"
AGREED = {"agree_to_external_processing": True}


async def delete_profiles(session: Any) -> None:
    await session.execute(text("DELETE FROM creator_profiles"))
    await session.commit()


class Server:
    """The application with imitated services, and one creator who is logged in."""

    def __init__(self, client: TestClient, database: Settings, media: Path) -> None:
        self.client = client
        self.database = database
        self.media = media
        self.sound = FakeTranscription()
        self.models = FakeModels()
        self.creator: dict[str, Any] = {}

    def upload(self, data: bytes, **options: Any) -> httpx2.Response:
        headers = self.creator["headers"] | options.pop("headers", {})
        return self.client.post(
            f"{URL}?platform=youtube", content=data, headers=headers, **options
        )

    def analyze(self, video_id: str, **body: Any) -> dict[str, Any]:
        started = self.client.post(
            f"{URL}/{video_id}/analysis", json=AGREED | body, **self.creator
        )
        assert started.status_code == 202, started.text
        return follow(self.client, started.json()["workflow_id"], **self.creator)

    def get(self, path: str, **params: Any) -> httpx2.Response:
        return self.client.get(f"{URL}{path}", params=params, **self.creator)

    def files(self) -> list[str]:
        return [p.name for p in self.media.iterdir()] if self.media.exists() else []

    def count(self, model: Any) -> int:
        found = []

        async def work(session: Any) -> None:
            found.append(await session.scalar(select(func.count()).select_from(model)))

        run(self.database, work)
        return found[0]


@pytest.fixture
def start(
    database: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Callable[..., Server]]:
    clients: list[TestClient] = []

    def begin(**settings: Any) -> Server:
        server = Server(None, database, tmp_path / "media")
        llm, create = video_service(server.media, server.sound, server.models, **settings)
        monkeypatch.setattr(main, "settings", database)
        monkeypatch.setattr(main, "LLMService", lambda _: llm)
        monkeypatch.setattr(main, "VideoService", lambda _s, infra, _l: create(infra))
        run(database, delete_profiles)  # The tests share the database.
        server.client = TestClient(main.app).__enter__()
        clients.append(server.client)
        main.app.state.infrastructure.redis = FakeRedis()
        server.creator = log_in_for_real(server.client)
        return server

    yield begin
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture(scope="module")
def video(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    return make_video(tmp_path_factory.mktemp("video") / "a.mp4").read_bytes()


def test_a_video_is_uploaded_analyzed_and_deleted(
    start: Callable[..., Server], video: bytes, caplog: Any
) -> None:
    server = start()
    response = server.upload(video, headers={"Video-Title": "Zwiebelsuppe%20%F0%9F%A7%85"})
    assert response.status_code == 201, response.text
    uploaded = response.json()
    assert uploaded["title"] == "Zwiebelsuppe 🧅"
    assert uploaded["mime_type"] == "video/mp4"
    assert uploaded["size_bytes"] == len(video)
    assert (uploaded["info"]["width"], uploaded["info"]["duration_seconds"]) == (320, "12.000")
    assert "local:" not in response.text and str(server.media) not in response.text
    assert len(server.files()) == 1
    id = uploaded["id"]
    assert server.get("").json()["items"] == [server.get(f"/{id}").json()] == [uploaded]
    assert server.get(f"/{id}/analysis").status_code == 404

    assert server.get("/options").json()["external_services"] == ["api.openai.com"]
    refused = server.client.post(f"{URL}/{id}/analysis", json={}, **server.creator)
    assert refused.status_code == 403
    assert "api.openai.com" in refused.json()["error"]["message"]
    assert server.sound.requests == server.models.requests == []

    done = server.analyze(id)
    assert done["status"] == "succeeded", done
    assert done["final_result"] == {
        "video_id": id,
        "speech": "analyzed",
        "pictures": "analyzed",
        "transcript_segments": 2,
        "frames": 3,
        "key_moments": 1,
    }
    analysis = server.get(f"/{id}/analysis").json()
    assert [item["text"] for item in analysis["transcript"]] == [SAID, SAID]
    assert [item["time"] for item in analysis["frames"]] == [0, 5, 10]
    result = analysis["result"]
    assert [item["text"] for item in result["summary"]] == [DRAFT["summary"][0]["text"]]
    assert result["summary"][0]["signals"] == ["speech", "pictures"]
    assert result["category"]["name"] == "food"
    [moment] = result["key_moments"]
    assert (moment["start"], moment["end"]) == pytest.approx((0, 3), abs=0.2)
    assert result["speakers"] is None
    assert result["transcription_model"] == "gpt-transcribe"
    assert any("supports them: 1" in text for text in result["limitations"])

    # What is private is only where it is deleted together with the video.
    async def nothing_private(session: Any) -> None:
        for table in ("agent_runs", "agent_events", *(f"langgraph.{t}" for t in TABLES)):
            rows = await session.execute(text(f"SELECT t::text FROM {table} t"))
            for row in rows:
                for secret in (SAID, SEEN, "SOUP DAY", "chops onions"):
                    assert secret not in row[0], table
                    assert secret.encode().hex() not in row[0], table
        [attempt] = await session.scalars(
            select(AgentRun).where(AgentRun.agent_name == "video_intelligence")
        )
        assert "gpt-transcribe" in attempt.model_version
        # The transcription did not say what it used, so no total may look exact.
        assert attempt.input_tokens is None and attempt.cost_usd is None

    run(server.database, nothing_private)
    for private in (SAID, SEEN, "chops onions", "Zwiebelsuppe", "transcription-secret"):
        assert private not in caplog.text

    assert server.client.delete(f"{URL}/{id}", **server.creator).status_code == 204
    assert server.files() == []
    assert server.get(f"/{id}").status_code == 404
    assert server.get(f"/{id}/analysis").status_code == 404
    assert server.count(VideoAnalysis) == server.count(ContentItem) == 0
    assert server.client.delete(f"{URL}/{id}", **server.creator).status_code == 404


def test_videos_of_others_look_like_missing_ones(
    start: Callable[..., Server], video: bytes
) -> None:
    server = start()
    id = server.upload(video).json()["id"]
    assert server.analyze(id)["status"] == "succeeded"
    calls = len(server.sound.requests)
    stranger = log_in_for_real(server.client)

    assert server.client.get(URL, **stranger).json()["total"] == 0
    for method, path in (
        ("GET", ""), ("DELETE", ""), ("GET", "/analysis"), ("POST", "/analysis"),
    ):  # fmt: skip
        options = {"json": AGREED} if method == "POST" else {}
        answers = [
            server.client.request(method, f"{URL}/{i}{path}", **options, **stranger)
            for i in (id, uuid.uuid4())
        ]
        assert [answer.status_code for answer in answers] == [404, 404]
        assert answers[0].json() == answers[1].json()

    # Nor through the general endpoint for workflows.
    body = {"user_request": "x", "task_type": "video_intelligence", "asset_id": id}
    started = server.client.post("/api/v1/workflows", json=body, **stranger).json()
    done = follow(server.client, started["workflow_id"], **stranger)
    assert (done["status"], done["error"]) == ("failed", "Video not found.")
    assert len(server.sound.requests) == calls
    assert len(server.files()) == 1


def test_consent_also_counts_in_the_general_endpoint(
    start: Callable[..., Server], video: bytes
) -> None:
    server = start()
    id = server.upload(video).json()["id"]
    for asset, expected in ((id, "api.openai.com"), (None, "asset_id")):
        body = {"user_request": "x", "task_type": "video_intelligence", "asset_id": asset}
        started = server.client.post("/api/v1/workflows", json=body, **server.creator)
        done = follow(server.client, started.json()["workflow_id"], **server.creator)
        assert done["status"] == "failed"
        assert expected in done["error"]
    assert server.sound.requests == server.models.requests == []


def test_bad_uploads_are_refused_and_leave_nothing(
    start: Callable[..., Server], video: bytes
) -> None:
    server = start(video_max_upload_mb=1, video_max_duration_seconds=11)

    def in_chunks() -> Iterator[bytes]:
        for _ in range(20):
            yield bytes(100_000)

    cases = [
        (b"", 415),
        (b"MZ" + bytes(100), 415),
        (video[: len(video) // 2], 422),
        (video, 422),  # Too long.
        (bytes(1024 * 1024 + 1), 413),
        (in_chunks(), 413),
    ]
    for data, status in cases:
        response = server.upload(data)
        assert response.status_code == status, response.text
        assert set(response.json()) == {"error"}
        if status == 413:
            assert response.json()["error"]["code"] == "content_too_large"
    assert server.upload(video, headers={"Video-Title": "a%0Ab"}).status_code == 422
    assert server.upload(video, headers={"Video-Title": "%FF"}).status_code == 422
    assert server.files() == []
    assert server.count(ContentItem) == server.count(ContentAsset) == 0


def test_the_space_of_a_creator_is_limited(start: Callable[..., Server], video: bytes) -> None:
    server = start(video_max_total_mb=1)
    size = len(video)
    fits = 1024 * 1024 // size
    codes = [server.upload(video).status_code for _ in range(fits + 1)]
    assert codes == [201] * fits + [413]
    server.creator = log_in_for_real(server.client)
    assert server.upload(video).status_code == 201


def test_repeating_an_analysis_replaces_it(start: Callable[..., Server], video: bytes) -> None:
    server = start()
    id = server.upload(video).json()["id"]
    first = server.analyze(id)
    before = server.get(f"/{id}/analysis").json()
    # Agreed once is enough.
    second = server.analyze(id, agree_to_external_processing=False)
    after = server.get(f"/{id}/analysis").json()

    assert first["status"] == second["status"] == "succeeded"
    assert server.count(VideoAnalysis) == 1
    assert before["id"] != after["id"] and before["created_at"] < after["created_at"]

    # The version without pictures is kept next to it, for comparisons.
    pictures = len(server.models.of_model(VISION))
    server.models.draft = {
        **DRAFT, "summary": [{"text": "Onions are chopped.", "evidence": ["a1", "v1"]}],
    }  # fmt: skip
    name = "video_intelligence_transcript_only"
    done = server.analyze(id, agent_name=name)
    assert done["final_result"]["pictures"] == "not_used"
    result = server.get(f"/{id}/analysis", agent_name=name).json()["result"]
    assert result["summary"][0]["evidence"] == ["a1"]
    assert result["vision_model"] is None
    assert len(server.models.of_model(VISION)) == pictures
    assert server.count(VideoAnalysis) == 2


def test_one_analysis_at_a_time(start: Callable[..., Server], video: bytes) -> None:
    server = start()
    id = server.upload(video).json()["id"]
    answer, server.sound.answer = server.sound.answer, {}
    may_finish = asyncio.Event()

    async def wait(request: httpx2.Request) -> httpx2.Response:
        await may_finish.wait()
        return httpx2.Response(200, json=answer)

    # Replaces the method for this one object's client.
    transport = main.app.state.videos._client._transport
    transport.handler = wait
    path = f"{URL}/{id}/analysis"
    started = server.client.post(path, json=AGREED, **server.creator)
    assert started.status_code == 202
    again = server.client.post(path, json=AGREED, **server.creator)
    assert again.status_code == 409
    # Meanwhile, the API answers.
    assert server.client.get("/health").status_code == 200
    server.client.portal.call(may_finish.set)
    done = follow(server.client, started.json()["workflow_id"], **server.creator)
    assert done["status"] == "succeeded"


def test_each_signal_can_be_missing(
    start: Callable[..., Server], video: bytes, tmp_path: Path
) -> None:
    server = start()
    server.models.draft = SEEN_ONLY
    silent = make_video(tmp_path / "silent.mp4", seconds=2, sound=None).read_bytes()
    id = server.upload(silent).json()["id"]
    assert server.analyze(id)["final_result"]["speech"] == "nothing_found"
    result = server.get(f"/{id}/analysis").json()["result"]
    assert "The video has no sound." in result["limitations"]
    # The model is told what is unknown, and that is not made up.
    [request] = server.models.of_model(MODEL)
    assert "# What was said\nUnknown" in request["messages"][-1]["content"]

    server.sound.status = 401
    id = server.upload(video).json()["id"]
    assert server.analyze(id)["final_result"]["speech"] == "failed"

    server.sound.status = 200
    server.models.draft = DRAFT
    server.models.vision_failure = httpx2.Response(400, json={})
    done = server.analyze(id)
    assert done["final_result"]["pictures"] == "failed"

    # Without any observation, no model is asked what the video is about.
    asked = len(server.models.of_model(MODEL))
    server.sound.status = 401
    failed = server.analyze(id)
    assert failed["status"] == "failed"
    assert failed["error"].startswith("Nothing could be recognized")
    assert len(server.models.of_model(MODEL)) == asked
    # The last good analysis stays.
    assert server.get(f"/{id}/analysis").json()["result"]["pictures"] == "failed"


def test_deleting_the_profile_deletes_the_files(
    start: Callable[..., Server], video: bytes
) -> None:
    server = start()
    for _ in range(2):
        assert server.upload(video).status_code == 201
    mine, server.creator = server.creator, log_in_for_real(server.client)
    kept = server.upload(video)
    assert kept.status_code == 201
    assert len(server.files()) == 3

    assert server.client.delete("/api/v1/creator/profile", **mine).status_code == 204
    assert len(server.files()) == 1
    assert server.get(f"/{kept.json()['id']}").status_code == 200


def test_a_profile_that_is_deleted_during_the_upload(
    start: Callable[..., Server], video: bytes
) -> None:
    server = start()

    def slow() -> Iterator[bytes]:
        yield video[:1000]
        # The application reads this in its own event loop.
        with ThreadPoolExecutor(1) as pool:
            pool.submit(run, server.database, delete_profiles).result()
        yield video[1000:]

    assert server.upload(slow()).status_code == 404
    assert server.files() == []


# Without the endpoints


async def add_video(app: Any, file: Path) -> tuple[UUID, UUID, UUID]:
    """Return the ids of the user, the profile, and the video."""
    user_id = await app.create_creator()
    service = app.services.video

    async def pieces():
        yield file.read_bytes()

    async with app.infrastructure.session_factory() as session:
        profile_id = await session.scalar(
            select(CreatorProfile.id).where(CreatorProfile.user_id == user_id)
        )
    asset = await service.upload(
        profile_id, pieces(), platform="youtube", title=None, announced_bytes=None
    )
    async with app.infrastructure.session_factory() as session:
        await videos.give_consent(session, profile_id, asset.id, service.external_services)
    return user_id, profile_id, asset.id


def with_app(database: Settings, tmp_path: Path, work: Callable[..., Awaitable[None]]) -> None:
    sound, models = FakeTranscription(), FakeModels()
    llm, create = video_service(tmp_path / "media", sound, models)

    def with_redis(infrastructure: Any) -> Any:
        infrastructure.redis = FakeRedis()
        return create(infrastructure)

    async def main() -> None:
        async with running_app(
            database, VideoIntelligenceAgent(), llm=llm, video=with_redis
        ) as app:
            ids = await add_video(app, make_video(tmp_path / "a.mp4"))
            await work(app, sound, *ids)

    asyncio.run(main())


def analysis_of(asset_id: UUID) -> WorkflowRequest:
    return WorkflowRequest(user_request="x", task_type="video_intelligence", asset_id=asset_id)


def test_an_interrupted_analysis_is_repeated_without_a_duplicate(
    database: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def work(app: Any, sound: Any, user_id: UUID, profile_id: UUID, asset_id: UUID) -> None:
        # The worker is lost right after it saved the analysis.
        save = videos.save_analysis
        saved = asyncio.Event()

        async def save_and_hang(*args: Any, **values: Any) -> None:
            await save(*args, **values)
            saved.set()
            await asyncio.sleep(60)

        monkeypatch.setattr(videos, "save_analysis", save_and_hang)
        task = asyncio.create_task(app.executor.start(user_id, analysis_of(asset_id)))
        await asyncio.wait_for(saved.wait(), 20)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        monkeypatch.setattr(videos, "save_analysis", save)

        async with app.infrastructure.session_factory() as session:
            workflow_id = await session.scalar(
                select(AgentRun.id).where(
                    AgentRun.creator_profile_id == profile_id, AgentRun.parent_run_id.is_(None)
                )
            )
        await app.lose_process(workflow_id)
        result = await app.executor.resume(user_id, workflow_id)
        assert result.status == RunStatus.SUCCEEDED, result.errors

        attempts = await app.attempts(workflow_id)
        assert [run.status for run in attempts] == [RunStatus.CANCELLED, RunStatus.SUCCEEDED]
        async with app.infrastructure.session_factory() as session:
            [analysis] = await session.scalars(
                select(VideoAnalysis).where(VideoAnalysis.content_asset_id == asset_id)
            )
            assert analysis.agent_run_id == attempts[1].id
            # The lost attempt can no longer save anything.
            with pytest.raises(LeaseLostError):
                await save(session, attempts[0].id, content_asset_id=asset_id)

    with_app(database, tmp_path, work)


def test_a_video_that_is_deleted_during_its_analysis(
    database: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def work(app: Any, sound: Any, user_id: UUID, profile_id: UUID, asset_id: UUID) -> None:
        save = videos.save_analysis

        async def delete_first(*args: Any, **values: Any) -> None:
            async with app.infrastructure.session_factory() as session:
                storage = app.services.video.storage
                assert await videos.delete_video(session, storage, profile_id, asset_id)
            await save(*args, **values)

        monkeypatch.setattr(videos, "save_analysis", delete_first)
        result = await app.executor.start(user_id, analysis_of(asset_id))
        assert result.status == RunStatus.FAILED
        assert result.error == "The video was deleted in the meantime."
        async with app.infrastructure.session_factory() as session:
            found = select(func.count()).where(VideoAnalysis.content_asset_id == asset_id)
            assert await session.scalar(found) == 0

    with_app(database, tmp_path, work)


def test_content_that_became_more_than_an_upload_stays(
    database: Settings, tmp_path: Path
) -> None:
    async def work(app: Any, sound: Any, user_id: UUID, profile_id: UUID, asset_id: UUID) -> None:
        async with app.infrastructure.session_factory() as session:
            asset = await videos.get_video(session, profile_id, asset_id)
            await session.execute(
                update(ContentItem)
                .where(ContentItem.id == asset.content_item_id)
                .values(body="My script")
            )
            await session.commit()
            storage = app.services.video.storage
            assert await videos.delete_video(session, storage, profile_id, asset_id)
            query = select(ContentItem.body).where(ContentItem.id == asset.content_item_id)
            assert await session.scalar(query) == "My script"

    with_app(database, tmp_path, work)


def test_a_missing_file_ends_the_analysis_before_it_costs_anything(
    database: Settings, tmp_path: Path
) -> None:
    async def work(app: Any, sound: Any, user_id: UUID, profile_id: UUID, asset_id: UUID) -> None:
        for path in (tmp_path / "media").iterdir():
            path.unlink()
        result = await app.executor.start(user_id, analysis_of(asset_id))
        assert result.status == RunStatus.FAILED
        assert result.error == VideoNotFoundError("The file of the video is missing.").message
        assert sound.requests == []

    with_app(database, tmp_path, work)
