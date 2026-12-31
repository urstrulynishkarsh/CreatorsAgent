"""Registration, login, and sessions."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pydantic import SecretStr
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.config import Settings
from app.models import AuthSession, RefreshToken, User
from app.services.passwords import hash_password, needs_rehash, verify_password
from app.services.tokens import (
    AccessTokenClaims,
    InvalidTokenError,
    create_access_token,
    create_refresh_token,
    hash_refresh_token,
    read_access_token,
)

logger = logging.getLogger(__name__)


class EmailTakenError(Exception):
    """An account with this email already exists."""


class InvalidCredentialsError(Exception):
    """Wrong email or password, or a disabled account. Never say which."""


@dataclass(frozen=True, repr=False)  # No repr, so the tokens cannot be logged.
class IssuedTokens:
    access_token: str
    refresh_token: str
    session_expires_at: datetime


async def register(
    session: AsyncSession, email: str, password: SecretStr, display_name: str | None
) -> User:
    user = User(
        email=email,
        display_name=display_name,
        password_hash=await hash_password(password),
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError as error:
        # Relying on the unique index also covers two requests at the same time.
        if error.orig.diag.constraint_name != "uq_users_email_lower":
            raise
        raise EmailTakenError from None
    logger.info("User registered", extra={"user_id": user.id})
    return user


async def login(
    session: AsyncSession, settings: Settings, email: str, password: SecretStr
) -> IssuedTokens:
    user = await session.scalar(
        select(User).where(func.lower(User.email) == email.lower())
    )
    password_hash = user.password_hash if user else None
    # Always checked, or a fast answer would reveal that the email is unknown.
    is_correct = await verify_password(password, password_hash)
    if not (is_correct and user and user.is_active):
        logger.info("Login failed")
        raise InvalidCredentialsError

    if needs_rehash(password_hash):
        user.password_hash = await hash_password(password)

    now = datetime.now(UTC)
    await session.execute(
        delete(AuthSession).where(
            AuthSession.user_id == user.id, AuthSession.expires_at <= now
        )
    )
    auth_session = AuthSession(
        user=user, expires_at=now + timedelta(days=settings.refresh_token_days)
    )
    session.add(auth_session)
    await session.flush()  # Assigns the session's id.
    tokens = _issue_tokens(session, settings, auth_session)
    await session.commit()
    logger.info(
        "User logged in", extra={"user_id": user.id, "session_id": auth_session.id}
    )
    return tokens


async def refresh(session: AsyncSession, settings: Settings, token: str) -> IssuedTokens:
    """Exchange a refresh token for new tokens. Each one works only once."""
    stored = await _find_refresh_token(session, token)
    tokens = _issue_tokens(session, settings, stored.session)
    stored.used_at = datetime.now(UTC)
    await session.commit()
    return tokens


async def logout(session: AsyncSession, token: str) -> None:
    """End the session, including access tokens that have not expired yet."""
    stored = await _find_refresh_token(session, token)
    stored.session.revoked_at = datetime.now(UTC)
    await session.commit()
    logger.info("User logged out", extra={"session_id": stored.session_id})


async def authenticate(session: AsyncSession, settings: Settings, token: str) -> User:
    """Return the user of an access token whose session is still active."""
    claims = read_access_token(settings, token)
    user = await session.scalar(
        select(User)
        .join(AuthSession, AuthSession.user_id == User.id)
        .where(
            User.id == claims.user_id,
            User.is_active,
            AuthSession.id == claims.session_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > datetime.now(UTC),
        )
    )
    if user is None:
        raise InvalidTokenError
    return user


def _issue_tokens(
    session: AsyncSession, settings: Settings, auth_session: AuthSession
) -> IssuedTokens:
    refresh_token = create_refresh_token()
    session.add(
        RefreshToken(
            token_hash=hash_refresh_token(refresh_token), session_id=auth_session.id
        )
    )
    return IssuedTokens(
        access_token=create_access_token(
            settings,
            AccessTokenClaims(
                user_id=auth_session.user_id, session_id=auth_session.id
            ),
        ),
        refresh_token=refresh_token,
        session_expires_at=auth_session.expires_at,
    )


async def _find_refresh_token(session: AsyncSession, token: str) -> RefreshToken:
    """Return a usable token, and end the session if this one was used before."""
    stored = await session.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == hash_refresh_token(token))
        .options(joinedload(RefreshToken.session).joinedload(AuthSession.user))
        # Locked, so that two requests cannot both use the same token.
        .with_for_update(of=RefreshToken)
    )
    now = datetime.now(UTC)
    if (
        stored is None
        or stored.session.revoked_at is not None
        or stored.session.expires_at <= now
        or not stored.session.user.is_active
    ):
        raise InvalidTokenError
    if stored.used_at is not None:
        # Either the thief or the owner is late. They cannot be told apart, so
        # both have to log in again.
        stored.session.revoked_at = now
        await session.commit()
        logger.warning(
            "Refresh token reused, session revoked",
            extra={
                "user_id": stored.session.user_id,
                "session_id": stored.session_id,
            },
        )
        raise InvalidTokenError
    return stored
