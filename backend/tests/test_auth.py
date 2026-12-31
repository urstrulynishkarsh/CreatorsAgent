"""Tests of the parts of authentication, without a database or Redis."""

import asyncio
import json
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from starlette.requests import Request

from app.api import auth as auth_api
from app.config import Settings, get_settings
from app.dependencies import (
    get_current_user,
    get_infrastructure,
    get_session,
    require_role,
)
from app.errors import register_error_handling
from app.main import app
from app.models import User
from app.models.enums import UserRole
from app.services import auth, passwords, tokens
from app.services.rate_limit import (
    RateLimit,
    RateLimitExceededError,
    RateLimitUnavailableError,
    count_attempt,
)
from tests.conftest import FakeRedis

SECRET = "test-signing-key-with-at-least-32-characters"
PASSWORD = "correct horse battery"
EMAIL = "creator@example.com"
CLAIMS = tokens.AccessTokenClaims(user_id=uuid.uuid4(), session_id=uuid.uuid4())


@pytest.fixture
def settings() -> Settings:
    return Settings(app_env="test", jwt_secret_key=SecretStr(SECRET))


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def api(settings: Settings, redis: FakeRedis) -> Iterator[TestClient]:
    """The real app, but without a database: tests replace the service functions."""
    app.dependency_overrides |= {
        get_settings: lambda: settings,
        get_session: lambda: None,
        get_infrastructure: lambda: SimpleNamespace(redis=redis),
    }
    yield TestClient(app)
    app.dependency_overrides.clear()


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# Passwords


def test_password_is_hashed_with_argon2id_and_a_new_salt() -> None:
    first = asyncio.run(passwords.hash_password(SecretStr(PASSWORD)))
    second = asyncio.run(passwords.hash_password(SecretStr(PASSWORD)))

    assert first.startswith("$argon2id$")
    assert PASSWORD not in first
    assert first != second
    assert not passwords.needs_rehash(first)


def test_password_verification() -> None:
    async def check() -> None:
        stored = await passwords.hash_password(SecretStr("caf\u00e9 au lait 123"))
        same, other = SecretStr("cafe\u0301 au lait 123"), SecretStr("wrong")

        assert await passwords.verify_password(same, stored)
        assert not await passwords.verify_password(other, stored)
        assert not await passwords.verify_password(same, None)
        assert not await passwords.verify_password(same, "not a hash")

    asyncio.run(check())


# Access tokens


def test_access_token_round_trip_and_contents(settings: Settings) -> None:
    token = tokens.create_access_token(settings, CLAIMS)
    payload = jwt.decode(token, options={"verify_signature": False})

    assert tokens.read_access_token(settings, token) == CLAIMS
    assert set(payload) == {"iss", "aud", "sub", "sid", "iat", "exp"}
    assert payload["exp"] - payload["iat"] == settings.access_token_minutes * 60


def forged(key: str = SECRET, algorithm: str = "HS256", **changes: object) -> str:
    now = datetime.now(UTC)
    payload = {
        "iss": tokens.ISSUER,
        "aud": tokens.AUDIENCE,
        "sub": str(CLAIMS.user_id),
        "sid": str(CLAIMS.session_id),
        "iat": now,
        "exp": now + timedelta(minutes=5),
    } | changes
    payload = {name: value for name, value in payload.items() if value is not None}
    return jwt.encode(payload, key, algorithm=algorithm)


BAD_TOKENS = {
    "expired": forged(exp=datetime.now(UTC) - timedelta(seconds=1)),
    "wrong key": forged(key="another-key-that-is-also-long-enough"),
    "unsigned": forged(key="", algorithm="none"),
    "other algorithm": forged(key=SECRET * 2, algorithm="HS512"),
    "wrong audience": forged(aud="another-api"),
    "wrong issuer": forged(iss="someone-else"),
    "no expiry": forged(exp=None),
    "no session": forged(sid=None),
    "malformed user": forged(sub="not-a-uuid"),
    "malformed session": forged(sid=123),
    "not a token": "garbage",
    "empty": "",
}


@pytest.mark.parametrize("token", BAD_TOKENS.values(), ids=BAD_TOKENS.keys())
def test_bad_access_tokens_are_rejected(
    settings: Settings, api: TestClient, token: str
) -> None:
    assert tokens.read_access_token(settings, forged()) == CLAIMS
    with pytest.raises(tokens.InvalidTokenError):
        tokens.read_access_token(settings, token)

    response = api.get("/api/v1/auth/me", headers=bearer(token))
    assert response.status_code == 401
    assert response.json()["error"]["message"] == "Not authenticated."


def test_tokens_are_never_signed_without_a_key() -> None:
    settings = Settings(app_env="test", jwt_secret_key=SecretStr(""))

    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        tokens.create_access_token(settings, CLAIMS)
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        tokens.read_access_token(settings, forged())


# Settings


@pytest.mark.parametrize(
    "values",
    [
        {"jwt_secret_key": "short-secret"},
        {"app_env": "production", "jwt_secret_key": ""},
        {"cors_origins": ["*"], "jwt_secret_key": SECRET},
    ],
)
def test_unsafe_settings_are_refused_without_showing_them(values: dict) -> None:
    with pytest.raises(ValidationError) as error:
        Settings(**values)
    assert "short-secret" not in str(error.value)
    assert SECRET not in str(error.value)


# Rate limiting


def test_attempts_over_the_limit_are_refused(redis: FakeRedis) -> None:
    limit = RateLimit("test", attempts=2, window_seconds=60)

    async def attempt() -> None:
        await count_attempt(redis, limit, EMAIL)
        await count_attempt(redis, limit, EMAIL)
        with pytest.raises(RateLimitExceededError) as error:
            await count_attempt(redis, limit, EMAIL)
        assert error.value.retry_after == 60
        await count_attempt(redis, limit, "someone-else@example.com")

    asyncio.run(attempt())
    assert EMAIL not in str(redis.counts)


def test_ipv6_addresses_are_limited_per_network() -> None:
    def address(host: str) -> str:
        return auth_api.client_address(Request({"type": "http", "client": (host, 1)}))

    assert address("192.0.2.1") == "192.0.2.1"
    assert address("2001:db8::1") == address("2001:db8::ffff") == "2001:db8::/64"


def test_login_is_refused_when_attempts_cannot_be_counted(
    api: TestClient, redis: FakeRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**_: object) -> None:
        raise RedisConnectionError("internal redis detail")

    monkeypatch.setattr(redis, "pipeline", fail)
    response = api.post(
        "/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD}
    )

    assert response.status_code == 503
    assert "redis" not in response.text


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        ("register", auth_api.REGISTER_PER_IP),
        ("login", auth_api.LOGIN_PER_IP),
        ("login", auth_api.LOGIN_PER_EMAIL),
    ],
)
def test_endpoints_are_rate_limited(
    api: TestClient, monkeypatch: pytest.MonkeyPatch, path: str, limit: RateLimit
) -> None:
    async def fail(*_: object) -> None:
        raise {
            "register": auth.EmailTakenError,
            "login": auth.InvalidCredentialsError,
        }[path]

    monkeypatch.setattr(auth, path, fail)

    def attempt(number: int) -> int:
        # The limit per email is only visible when the email stays the same.
        name = "same" if limit is auth_api.LOGIN_PER_EMAIL else f"user{number}"
        body = {"email": f"{name}@example.com", "password": PASSWORD}
        return api.post(f"/api/v1/auth/{path}", json=body)

    before = [attempt(number).status_code for number in range(limit.attempts)]
    refused = attempt(limit.attempts)

    assert set(before) == {409 if path == "register" else 401}
    assert refused.status_code == 429
    assert refused.headers["retry-after"] == str(limit.window_seconds)
    assert refused.json()["error"]["code"] == "too_many_requests"


# Endpoints


@pytest.mark.parametrize(
    "changes",
    [
        {"email": "not-an-email"},
        {"password": "too-short"},
        {"password": "x" * 129},
        {"display_name": "   "},
        {"display_name": "null\x00byte"},
        {"role": "admin"},
    ],
    ids=str,
)
def test_registration_validates_input_without_repeating_the_password(
    api: TestClient, changes: dict[str, str]
) -> None:
    body = {"email": EMAIL, "password": PASSWORD} | changes
    response = api.post("/api/v1/auth/register", json=body)

    assert response.status_code == 422
    assert body["password"] not in response.text


@pytest.mark.parametrize("environment", ["test", "production"])
def test_refresh_token_is_only_in_a_protected_cookie(
    api: TestClient, monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    settings = Settings(app_env=environment, jwt_secret_key=SecretStr(SECRET))
    app.dependency_overrides[get_settings] = lambda: settings

    async def log_in(*_: object) -> auth.IssuedTokens:
        expires_at = datetime.now(UTC) + timedelta(days=1)
        return auth.IssuedTokens("access", "refresh-value", expires_at)

    monkeypatch.setattr(auth, "login", log_in)
    response = api.post(
        "/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD}
    )
    cookie = response.headers["set-cookie"]

    assert response.json() == {
        "access_token": "access",
        "token_type": "bearer",
        "expires_in": 900,
    }
    assert "creatoros_refresh_token=refresh-value" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie
    assert "Path=/api/v1/auth" in cookie
    assert ("Secure" in cookie) == (environment == "production")
    assert response.headers["cache-control"] == "no-store"


def test_endpoints_reject_missing_tokens(api: TestClient) -> None:
    me = api.get("/api/v1/auth/me")

    assert me.status_code == 401
    assert me.headers["www-authenticate"] == "Bearer"
    assert api.post("/api/v1/auth/refresh").status_code == 401
    assert api.post("/api/v1/auth/logout").status_code == 401


def test_endpoints_return_503_without_a_signing_key(api: TestClient) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        app_env="test", jwt_secret_key=SecretStr("")
    )

    response = api.get("/api/v1/auth/me", headers=bearer(forged()))
    assert response.status_code == 503


def test_cookies_are_allowed_only_from_configured_origins(client: TestClient) -> None:
    allowed = get_settings().cors_origins[0]
    accepted = client.get("/health", headers={"Origin": allowed})
    rejected = client.get("/health", headers={"Origin": "https://evil.example"})

    assert accepted.headers["access-control-allow-credentials"] == "true"
    assert "access-control-allow-origin" not in rejected.headers


@pytest.mark.parametrize(
    ("user", "status"),
    [
        (None, 401),
        (User(role=UserRole.CREATOR), 403),
        (User(role=UserRole.ADMIN), 200),
    ],
    ids=["guest", "creator", "admin"],
)
def test_role_requirement(user: User | None, status: int) -> None:
    app = FastAPI()
    register_error_handling(app)
    app.dependency_overrides[get_current_user] = lambda: user

    @app.get("/admin", dependencies=[Depends(require_role(UserRole.ADMIN))])
    async def admin() -> None:
        return None

    assert TestClient(app).get("/admin").status_code == status


def test_issued_tokens_do_not_show_in_logs(caplog: pytest.LogCaptureFixture) -> None:
    issued = auth.IssuedTokens("access-value", "refresh-value", datetime.now(UTC))
    with caplog.at_level(logging.INFO):
        logging.getLogger("app.test").info("%s", issued)

    assert "-value" not in caplog.text
    assert json.dumps({"tokens": issued}, default=str).count("-value") == 0
