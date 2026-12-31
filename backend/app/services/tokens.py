"""Creates and checks access tokens (JWT) and refresh tokens (random strings)."""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

from app.config import Settings

# Fixed here and never read from the token, so a token cannot choose a weaker one.
ALGORITHM = "HS256"
ISSUER = "creatoros"
AUDIENCE = "creatoros-api"


class InvalidTokenError(Exception):
    """The token is malformed, forged, expired, used, or revoked."""


@dataclass(frozen=True)
class AccessTokenClaims:
    user_id: uuid.UUID
    session_id: uuid.UUID


def _signing_key(settings: Settings) -> str:
    key = settings.jwt_secret_key.get_secret_value()
    if not key:
        raise RuntimeError("Set JWT_SECRET_KEY to create or check access tokens.")
    return key


def create_access_token(settings: Settings, claims: AccessTokenClaims) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": str(claims.user_id),
            "sid": str(claims.session_id),
            "iat": now,
            "exp": now + timedelta(minutes=settings.access_token_minutes),
        },
        _signing_key(settings),
        algorithm=ALGORITHM,
    )


def read_access_token(settings: Settings, token: str) -> AccessTokenClaims:
    """Check the signature and expiry. Does not check whether it was revoked."""
    key = _signing_key(settings)
    try:
        payload = jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            issuer=ISSUER,
            audience=AUDIENCE,
            options={"require": ["iss", "aud", "sub", "sid", "iat", "exp"]},
        )
        return AccessTokenClaims(
            user_id=uuid.UUID(payload["sub"]), session_id=uuid.UUID(payload["sid"])
        )
    except (jwt.PyJWTError, ValueError, TypeError, AttributeError) as error:
        raise InvalidTokenError from error


def create_refresh_token() -> str:
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
