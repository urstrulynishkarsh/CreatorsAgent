"""Authentication from end to end, in a temporary PostgreSQL database.

Skipped unless RUN_POSTGRES_TESTS=1. Redis is replaced by a fake.
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import AuthSession, RefreshToken, User
from app.services import auth
from app.services.tokens import hash_refresh_token
from tests.postgres import needs_postgres, run

pytestmark = needs_postgres

URL = "/api/v1/auth"
COOKIE = "creatoros_refresh_token"
PASSWORD = "correct horse battery"


@pytest.fixture
def email(api: TestClient) -> str:
    """The address of a newly registered user."""
    address = f"{uuid.uuid4().hex}@example.com"
    assert register(api, address).status_code == 201
    return address


def register(api: TestClient, email: str):
    return api.post(f"{URL}/register", json={"email": email, "password": PASSWORD})


def log_in(api: TestClient, email: str, password: str = PASSWORD):
    return api.post(f"{URL}/login", json={"email": email, "password": password})


def me(api: TestClient, access_token: str) -> int:
    headers = {"Authorization": f"Bearer {access_token}"}
    return api.get(f"{URL}/me", headers=headers).status_code


def refresh_with(api: TestClient, token: str):
    api.cookies.clear()
    return api.post(f"{URL}/refresh", headers={"Cookie": f"{COOKIE}={token}"})


def change_user(database: Settings, email: str, **values: object) -> None:
    async def work(session: AsyncSession) -> None:
        await session.execute(update(User).where(User.email == email).values(**values))
        await session.commit()

    run(database, work)


def test_registration_stores_only_a_hash(api: TestClient, database: Settings) -> None:
    address = f"New.{uuid.uuid4().hex}@Example.com"
    response = api.post(
        f"{URL}/register",
        json={"email": address, "password": PASSWORD, "display_name": " Nia "},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["email"] == address.lower()
    assert (body["display_name"], body["role"]) == ("Nia", "creator")
    assert "password" not in response.text and "argon2" not in response.text

    async def check(session: AsyncSession) -> None:
        user = await session.get(User, uuid.UUID(body["id"]))
        assert user.password_hash.startswith("$argon2id$")

    run(database, check)


def test_duplicate_email_is_rejected_in_any_case(api: TestClient, email: str) -> None:
    response = register(api, email.upper())

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


def test_login_gives_access(api: TestClient, email: str) -> None:
    response = log_in(api, email.upper())

    assert response.status_code == 200
    assert me(api, response.json()["access_token"]) == 200


def test_all_login_failures_look_the_same(
    api: TestClient, email: str, database: Settings
) -> None:
    disabled = f"{uuid.uuid4().hex}@example.com"
    no_password = f"{uuid.uuid4().hex}@example.com"
    register(api, disabled)
    register(api, no_password)
    change_user(database, disabled, is_active=False)
    change_user(database, no_password, password_hash=None)

    responses = [
        log_in(api, email, "wrong password"),
        log_in(api, "unknown@example.com"),
        log_in(api, disabled),
        log_in(api, no_password),
    ]

    assert {response.status_code for response in responses} == {401}
    assert len({response.text for response in responses}) == 1
    assert all("set-cookie" not in response.headers for response in responses)


def test_refresh_rotates_and_replay_ends_the_session(
    api: TestClient, email: str, database: Settings
) -> None:
    log_in(api, email)
    first = api.cookies[COOKIE]
    response = api.post(f"{URL}/refresh")
    second = api.cookies[COOKIE]
    access_token = response.json()["access_token"]

    assert response.status_code == 200
    assert second != first
    assert me(api, access_token) == 200

    async def check(session: AsyncSession) -> None:
        for token, used in ((first, True), (second, False)):
            assert await session.get(RefreshToken, token) is None
            stored = await session.get(RefreshToken, hash_refresh_token(token))
            assert (stored.used_at is not None) == used

    run(database, check)

    assert refresh_with(api, first).status_code == 401  # A replay.
    assert refresh_with(api, second).status_code == 401
    assert me(api, access_token) == 401


def test_simultaneous_refreshes_cannot_both_succeed(
    api: TestClient, email: str, database: Settings
) -> None:
    log_in(api, email)
    token = api.cookies[COOKIE]

    async def work(first: AsyncSession) -> None:
        # The first request has read the token but not yet saved that it was used.
        stored = await auth._find_refresh_token(first, token)
        async with AsyncSession(first.bind, expire_on_commit=False) as second:
            other = asyncio.create_task(auth.refresh(second, database, token))
            await asyncio.wait([other], timeout=0.3)
            stored.used_at = datetime.now(UTC)
            await first.commit()
            with pytest.raises(auth.InvalidTokenError):
                await other

    run(database, work)


def test_logout_revokes_everything_from_that_login_only(
    api: TestClient, email: str
) -> None:
    other_device = log_in(api, email).json()["access_token"]
    access_token = log_in(api, email).json()["access_token"]
    refresh_token = api.cookies[COOKIE]

    response = api.post(f"{URL}/logout")

    assert response.status_code == 204
    assert COOKIE not in api.cookies
    assert me(api, access_token) == 401
    assert me(api, other_device) == 200
    assert refresh_with(api, refresh_token).status_code == 401


def test_expired_session_is_rejected_and_later_removed(
    api: TestClient, email: str, database: Settings
) -> None:
    access_token = log_in(api, email).json()["access_token"]
    refresh_token = api.cookies[COOKIE]
    session_id = uuid.UUID(
        jwt.decode(access_token, options={"verify_signature": False})["sid"]
    )

    async def expire(session: AsyncSession) -> None:
        auth_session = await session.get(AuthSession, session_id)
        auth_session.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()

    async def check_removed(session: AsyncSession) -> None:
        assert await session.get(AuthSession, session_id) is None
        tokens = select(func.count()).where(RefreshToken.session_id == session_id)
        assert await session.scalar(tokens) == 0

    run(database, expire)
    assert me(api, access_token) == 401
    assert refresh_with(api, refresh_token).status_code == 401
    log_in(api, email)
    run(database, check_removed)


def test_disabling_a_user_ends_their_sessions(
    api: TestClient, email: str, database: Settings
) -> None:
    access_token = log_in(api, email).json()["access_token"]
    change_user(database, email, is_active=False)

    assert me(api, access_token) == 401
    assert api.post(f"{URL}/refresh").status_code == 401


def test_login_upgrades_an_outdated_hash(
    api: TestClient, email: str, database: Settings
) -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=1024).hash(PASSWORD)
    change_user(database, email, password_hash=weak)
    assert log_in(api, email).status_code == 200

    async def check(session: AsyncSession) -> None:
        user = await session.scalar(select(User).where(User.email == email))
        assert user.password_hash != weak

    run(database, check)
    assert log_in(api, email).status_code == 200


def test_nothing_secret_or_personal_is_logged(
    api: TestClient, email: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        register(api, email)
        log_in(api, email, "wrong password")
        access_token = log_in(api, email).json()["access_token"]
        first = api.cookies[COOKIE]
        api.post(f"{URL}/refresh")
        second = api.cookies[COOKIE]
        refresh_with(api, first)

    logged = caplog.text + "".join(str(vars(record)) for record in caplog.records)
    assert "Refresh token reused" in logged
    for secret in (PASSWORD, "wrong password", access_token, first, second, email):
        assert secret not in logged
