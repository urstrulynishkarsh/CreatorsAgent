"""Creator profiles and memories end to end, in a temporary PostgreSQL database.

Skipped unless RUN_POSTGRES_TESTS=1.
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import AgentRun, AuditLog, CreatorMemory, CreatorProfile, User
from app.models.agents import EMBEDDING_DIMENSIONS
from app.models.enums import ActorType, MemoryKind, MemorySource, MemoryStatus
from app.schemas.creator_input import CreatorProfileWrite
from app.services import memories, profiles
from tests.postgres import needs_postgres, run

pytestmark = needs_postgres

PASSWORD = "correct horse battery"
PROFILE = {
    "name": "Nia Cooks",
    "niche": "Vegetarian cooking",
    "bio": "Weeknight recipes.\nNo fuss.",
    "target_audience": "Working parents",
    "brand_voice": "Warm and practical",
    "preferred_language": "pt-BR",
    "posting_frequency": "2 videos a week",
    "primary_platforms": ["youtube", "instagram"],
    "preferred_formats": ["video", "reel"],
    "content_goals": ["Reach 50,000 subscribers"],
    "topics_to_avoid": ["Crash diets", 'Quotes " and, commas {}'],
    "competitors": ["@another_cook", "https://www.youtube.com/@third"],
    "timezone": "Asia/Kolkata",
}


class Creator:
    """A logged-in user, and the requests they can make."""

    def __init__(self, api: TestClient) -> None:
        self.api = api
        login = {"email": f"{uuid.uuid4().hex}@example.com", "password": PASSWORD}
        registered = api.post("/api/v1/auth/register", json=login)
        self.user_id = uuid.UUID(registered.json()["id"])
        self.token = api.post("/api/v1/auth/login", json=login).json()["access_token"]

    def request(self, method: str, path: str, **options: object):
        headers = {"Authorization": f"Bearer {self.token}"}
        url = f"/api/v1/creator{path}"
        return self.api.request(method, url, headers=headers, **options)

    def create_profile(self, **changes: object) -> dict:
        response = self.request("POST", "/profile", json=PROFILE | changes)
        assert response.status_code == 201, response.text
        return response.json()

    def remember(self, content: str, kind: str = "general", **values: object) -> dict:
        body = {"content": content, "kind": kind} | values
        response = self.request("POST", "/memories", json=body)
        assert response.status_code == 201, response.text
        return response.json()

    def recall(self, **params: object) -> list[str]:
        response = self.request("GET", "/memories", params=params)
        assert response.status_code == 200, response.text
        return [memory["content"] for memory in response.json()["items"]]


@pytest.fixture
def newcomer(api: TestClient) -> Creator:
    """A user without a creator profile."""
    return Creator(api)


@pytest.fixture
def creator(api: TestClient) -> Creator:
    creator = Creator(api)
    creator.create_profile()
    return creator


@pytest.fixture
def stranger(api: TestClient) -> Creator:
    stranger = Creator(api)
    stranger.create_profile(name="Stranger")
    return stranger


# Profile


def test_profile_is_saved_and_returned(newcomer: Creator) -> None:
    created = newcomer.create_profile()

    assert {name: created[name] for name in PROFILE} == PROFILE
    assert created["user_id"] == str(newcomer.user_id)
    assert newcomer.request("GET", "/profile").json() == created


def test_profile_with_only_a_name(newcomer: Creator) -> None:
    response = newcomer.request("POST", "/profile", json={"name": "Nia"})

    assert response.status_code == 201
    body = response.json()
    assert (body["niche"], body["competitors"], body["timezone"]) == (None, [], "UTC")


def test_second_profile_is_refused(creator: Creator) -> None:
    response = creator.request("POST", "/profile", json={"name": "Second"})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"
    assert creator.request("GET", "/profile").json()["name"] == PROFILE["name"]


def test_simultaneous_profiles_cannot_both_be_created(
    newcomer: Creator, database: Settings
) -> None:
    async def work(first: AsyncSession) -> None:
        first.add(CreatorProfile(user_id=newcomer.user_id, name="First"))
        await first.flush()
        async with AsyncSession(first.bind, expire_on_commit=False) as second:
            other = asyncio.create_task(
                profiles.create_profile(
                    second, newcomer.user_id, CreatorProfileWrite(name="Second")
                )
            )
            await asyncio.wait([other], timeout=0.3)
            await first.commit()
            with pytest.raises(profiles.ProfileExistsError):
                await other

    run(database, work)


def test_put_replaces_the_whole_profile(creator: Creator) -> None:
    before = creator.request("GET", "/profile").json()
    response = creator.request(
        "PUT", "/profile", json={"name": "New", "preferred_formats": ["short"]}
    )

    assert response.status_code == 200
    after = response.json()
    assert (after["name"], after["preferred_formats"]) == ("New", ["short"])
    assert (after["niche"], after["competitors"], after["timezone"]) == (None, [], "UTC")
    assert (after["id"], after["created_at"]) == (before["id"], before["created_at"])
    assert after["updated_at"] > before["updated_at"]
    assert creator.request("GET", "/profile").json() == after


def test_everything_needs_a_profile_first(newcomer: Creator) -> None:
    memory = {"kind": "general", "content": "Text"}
    path = f"/memories/{uuid.uuid4()}"
    responses = [
        newcomer.request("GET", "/profile"),
        newcomer.request("PUT", "/profile", json=PROFILE),
        newcomer.request("DELETE", "/profile"),
        newcomer.request("GET", "/memories"),
        newcomer.request("POST", "/memories", json=memory),
        newcomer.request("GET", path),
        newcomer.request("PATCH", path, json={"status": "archived"}),
        newcomer.request("DELETE", path),
    ]

    assert {response.status_code for response in responses} == {404}
    assert {response.json()["error"]["message"] for response in responses} == {
        "You do not have a creator profile yet."
    }


def test_deleting_a_profile_removes_its_data_but_not_the_account_or_audit_log(
    creator: Creator, stranger: Creator, database: Settings
) -> None:
    memory_id = uuid.UUID(creator.remember("Something")["id"])
    stranger.remember("Kept")

    async def add_audit_entry(session: AsyncSession) -> None:
        session.add(
            AuditLog(
                actor_type=ActorType.USER,
                user_id=creator.user_id,
                action="content_item.created",
            )
        )
        await session.commit()

    async def check(session: AsyncSession) -> None:
        assert await session.get(CreatorMemory, memory_id) is None
        assert await session.get(User, creator.user_id) is not None
        audit = select(AuditLog).where(AuditLog.user_id == creator.user_id)
        assert await session.scalar(audit) is not None

    run(database, add_audit_entry)
    assert creator.request("DELETE", "/profile").status_code == 204
    run(database, check)
    assert creator.request("GET", "/profile").status_code == 404
    assert stranger.recall() == ["Kept"]
    creator.create_profile()  # Starting over is possible.
    assert creator.recall() == []


# Memories


def test_memory_is_saved_and_returned(creator: Creator) -> None:
    details = {"video": "abc", "scores": [1, 2.5, None, True], "text": "emoji 🍲"}
    created = creator.remember(
        "Never uses\nclickbait", "rejected_suggestion", confidence=0.8, details=details
    )

    assert created["content"] == "Never uses\nclickbait"
    assert (created["kind"], created["source"]) == ("rejected_suggestion", "creator")
    assert (created["confidence"], created["details"]) == (0.8, details)
    assert (created["status"], created["source_run_id"]) == ("active", None)
    assert "embedding" not in created
    read = creator.request("GET", f"/memories/{created['id']}")
    assert (read.status_code, read.json()) == (200, created)


def test_every_kind_can_be_saved_and_filtered(creator: Creator) -> None:
    for kind in MemoryKind:
        creator.remember(f"About {kind}", kind)

    for kind in MemoryKind:
        assert creator.recall(kind=kind) == [f"About {kind}"]
    assert len(creator.recall()) == len(MemoryKind)


def test_new_creator_has_no_memories(creator: Creator) -> None:
    response = creator.request("GET", "/memories")

    assert response.json() == {"items": [], "total": 0, "limit": 20, "offset": 0}


def test_pages_are_complete_and_start_with_the_most_recent(
    creator: Creator, database: Settings
) -> None:
    contents = [f"Memory {number}" for number in range(5)]
    ids = [uuid.UUID(creator.remember(content)["id"]) for content in contents]

    async def give_two_the_same_time(session: AsyncSession) -> None:
        now = datetime.now(UTC)
        for position, memory_id in enumerate(ids):
            created_at = now + timedelta(minutes=max(position, 1))
            await session.execute(
                update(CreatorMemory)
                .where(CreatorMemory.id == memory_id)
                .values(created_at=created_at)
            )
        await session.commit()

    run(database, give_two_the_same_time)
    pages = [creator.recall(limit=2, offset=offset) for offset in (0, 2, 4, 6)]

    assert [len(page) for page in pages] == [2, 2, 1, 0]
    found = [content for page in pages for content in page]
    assert found[:3] == ["Memory 4", "Memory 3", "Memory 2"]
    assert sorted(found) == contents
    response = creator.request("GET", "/memories", params={"limit": 2, "offset": 6})
    assert response.json()["total"] == 5


def test_search_ignores_case_and_treats_symbols_as_text(creator: Creator) -> None:
    creator.remember("Loves LENTIL soup", "preference")
    creator.remember("Grew 100% in May", "performance_insight")
    creator.remember("Grew 100 followers", "performance_insight")

    assert creator.recall(q="lentil") == ["Loves LENTIL soup"]
    assert creator.recall(q="100%") == ["Grew 100% in May"]
    assert creator.recall(q="_") == []
    assert creator.recall(q="' OR 1=1 --") == []
    assert creator.recall(q="lentil", kind="performance_insight") == []


def test_only_the_given_fields_change(creator: Creator) -> None:
    before = creator.remember("Likes long intros", confidence=0.5, details={"a": 1})
    path = f"/memories/{before['id']}"
    response = creator.request(
        "PATCH", path, json={"content": "Likes short intros", "confidence": None}
    )

    assert response.status_code == 200
    after = response.json()
    assert after["updated_at"] > before["updated_at"]
    assert after == before | {
        "content": "Likes short intros",
        "confidence": None,
        "updated_at": after["updated_at"],
    }
    assert creator.request("GET", path).json() == after


def test_archiving_hides_a_memory_until_it_is_restored(creator: Creator) -> None:
    path = f"/memories/{creator.remember('Old habit')['id']}"
    creator.remember("Current habit")

    response = creator.request("PATCH", path, json={"status": "archived"})
    assert (response.status_code, response.json()["status"]) == (200, "archived")
    assert creator.recall() == ["Current habit"]
    assert creator.recall(status="archived") == ["Old habit"]
    assert creator.request("GET", path).status_code == 200

    creator.request("PATCH", path, json={"status": "active"})
    assert len(creator.recall()) == 2


def test_deleting_removes_the_row(creator: Creator, database: Settings) -> None:
    memory_id = creator.remember("Private")["id"]
    path = f"/memories/{memory_id}"

    async def check(session: AsyncSession) -> None:
        assert await session.get(CreatorMemory, uuid.UUID(memory_id)) is None

    assert creator.request("DELETE", path).status_code == 204
    run(database, check)
    assert creator.request("GET", path).status_code == 404
    assert creator.request("DELETE", path).status_code == 404


def test_other_creators_cannot_reach_a_memory(
    creator: Creator, stranger: Creator
) -> None:
    memory = creator.remember("Private plan")
    own, unknown = f"/memories/{memory['id']}", f"/memories/{uuid.uuid4()}"

    for method, options in (
        ("GET", {}),
        ("PATCH", {"json": {"content": "Hacked"}}),
        ("DELETE", {}),
    ):
        response = stranger.request(method, own, **options)
        assert response.status_code == 404
        # The answer does not reveal that the memory exists.
        assert response.text == stranger.request(method, unknown, **options).text

    assert stranger.recall() == stranger.recall(q="Private") == []
    assert creator.request("GET", own).json() == memory


def test_profiles_are_separate_and_the_owner_cannot_be_chosen(
    creator: Creator, stranger: Creator
) -> None:
    owner = {"user_id": str(creator.user_id)}
    stranger.request("PUT", "/profile", json={"name": "Changed"})
    refused = stranger.request("PUT", "/profile", json={"name": "Hacked"} | owner)
    # An unknown query parameter has no effect.
    read = stranger.request("GET", "/profile", params=owner)

    assert refused.status_code == 422
    assert read.json()["name"] == "Changed"
    assert creator.request("GET", "/profile").json()["name"] == PROFILE["name"]


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
        {"offset": 10**30},
        {"kind": "secret"},
        {"status": "deleted"},
        {"q": ""},
        {"q": "nul \x00"},
    ],
    ids=str,
)
def test_invalid_filters_are_refused(creator: Creator, params: dict) -> None:
    response = creator.request("GET", "/memories", params=params)
    assert response.status_code == 422


def test_invalid_input_is_explained_without_repeating_it(creator: Creator) -> None:
    body = {"kind": "general", "content": "x", "confidence": 5, "note": "private text"}
    response = creator.request("POST", "/memories", json=body)

    assert response.status_code == 422
    fields = {detail["field"] for detail in response.json()["error"]["details"]}
    assert fields == {"body.confidence", "body.note"}
    assert "private text" not in response.text
    assert creator.request("GET", "/memories/not-a-uuid").status_code == 422
    assert creator.recall() == []


def test_personal_text_is_not_logged(
    creator: Creator, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        path = f"/memories/{creator.remember('Secret plan')['id']}"
        creator.request("PATCH", path, json={"content": "Secret correction"})
        creator.request("DELETE", path)
        creator.request("DELETE", "/profile")

    logged = caplog.text + "".join(str(vars(record)) for record in caplog.records)
    assert "Creator profile deleted" in logged
    for text in ("Secret", PROFILE["name"], PROFILE["bio"], creator.token):
        assert text not in logged


# For the agents to come


class FakeEmbedder:
    """Returns the same vector for every text."""

    model = "fake-model"

    async def embed(self, text: str) -> list[float]:
        return vector(1, 0)


def vector(*start: float) -> list[float]:
    return [*start, *[0.0] * (EMBEDDING_DIMENSIONS - len(start))]


def test_similar_memories_and_clearing_of_outdated_embeddings(
    creator: Creator, stranger: Creator, database: Settings
) -> None:
    async def profile_id(session: AsyncSession, owner: Creator) -> uuid.UUID:
        return (await profiles.get_profile(session, owner.user_id)).id

    async def similar(session: AsyncSession) -> list[str]:
        found = await memories.search_similar(
            session, await profile_id(session, creator), "any text", FakeEmbedder()
        )
        return [memory.content for memory in found]

    async def add_and_search(session: AsyncSession) -> None:
        def add(content: str, owner: uuid.UUID, *start: float, **values: object):
            session.add(
                CreatorMemory(
                    creator_profile_id=owner,
                    content=content,
                    kind=MemoryKind.GENERAL,
                    source=MemorySource.CREATOR,
                    embedding=vector(*start),
                    **{"embedding_model": "fake-model"} | values,
                )
            )

        own = await profile_id(session, creator)
        add("far", own, 0, 1)
        add("near", own, 1, 0.1)
        add("archived", own, 1, 0, status=MemoryStatus.ARCHIVED)
        add("other model", own, 1, 0, embedding_model="old-model")
        add("other creator", await profile_id(session, stranger), 1, 0)
        await session.commit()
        assert await similar(session) == ["near", "far"]

    async def check_cleared(session: AsyncSession) -> None:
        assert await similar(session) == ["far"]
        memory = await session.scalar(
            select(CreatorMemory).where(CreatorMemory.content == "corrected")
        )
        assert memory.embedding is None and memory.embedding_model is None

    creator.remember("no embedding")
    run(database, add_and_search)
    near = creator.request("GET", "/memories", params={"q": "near"}).json()["items"][0]
    path = f"/memories/{near['id']}"
    creator.request("PATCH", path, json={"confidence": 1})  # Keeps the embedding.
    run(database, lambda session: expect(similar(session), ["near", "far"]))
    creator.request("PATCH", path, json={"content": "corrected"})
    run(database, check_cleared)


async def expect(actual, expected: object) -> None:
    assert await actual == expected


def test_memories_from_agents_show_their_origin(
    creator: Creator, database: Settings
) -> None:
    async def add(session: AsyncSession) -> None:
        profile = await profiles.get_profile(session, creator.user_id)
        session.add(
            CreatorMemory(
                creator_profile_id=profile.id,
                source_run=AgentRun(creator_profile_id=profile.id, agent_name="writer"),
                kind=MemoryKind.CORRECTION,
                source=MemorySource.AGENT,
                content="Learned",
            )
        )
        await session.commit()

    run(database, add)
    memory = creator.request("GET", "/memories").json()["items"][0]
    assert memory["source"] == "agent"
    assert memory["source_run_id"] is not None
