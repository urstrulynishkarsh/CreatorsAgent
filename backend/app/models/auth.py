"""Logins and their refresh tokens. Internal: never returned by the API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAt, UUIDPrimaryKey

if TYPE_CHECKING:
    from app.models.creators import User


class AuthSession(UUIDPrimaryKey, CreatedAt, Base):
    """One login on one device. Access tokens name it, so revoking it ends them."""

    __tablename__ = "auth_sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # Fixed at login. Also when its refresh tokens expire.
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]

    user: Mapped[User] = relationship()


class RefreshToken(CreatedAt, Base):
    """A single-use token. Used ones are kept, so that a replay can be recognized."""

    __tablename__ = "refresh_tokens"

    # SHA-256 of the token. A slow hash is not needed for a long random value.
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("auth_sessions.id", ondelete="CASCADE"), index=True
    )
    used_at: Mapped[datetime | None]

    session: Mapped[AuthSession] = relationship()
