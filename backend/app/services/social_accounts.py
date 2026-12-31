"""The accounts that creators connected, and what their platforms gave us.

Only `read_credentials` reads tokens. Everything else works without the key that
encrypts them.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from cryptography.fernet import InvalidToken
from sqlalchemy import ColumnElement, delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.analytics.schemas import PlatformAccount, Tokens
from app.models import (
    ContentAsset,
    ContentItem,
    ContentMetric,
    ResearchReport,
    SocialAccount,
)
from app.models.enums import AccountStatus, Platform
from app.services.research_reports import without_data

logger = logging.getLogger(__name__)

WITHOUT_TOKENS = (defer(SocialAccount.access_token), defer(SocialAccount.refresh_token))


@dataclass(frozen=True)
class Credentials:
    # None if they were removed, or cannot be decrypted anymore.
    tokens: Tokens | None
    # Changes with every update. Later writes name it, so that they cannot overwrite a
    # connection that the creator made in the meantime.
    version: datetime


async def list_accounts(session: AsyncSession, profile_id: UUID) -> list[SocialAccount]:
    """Oldest first, without their tokens."""
    return list(
        await session.scalars(
            select(SocialAccount)
            .where(SocialAccount.creator_profile_id == profile_id)
            .options(*WITHOUT_TOKENS)
            .order_by(SocialAccount.created_at, SocialAccount.id)
        )
    )


async def save_connection(
    session: AsyncSession,
    profile_id: UUID,
    platform: Platform,
    account: PlatformAccount,
    tokens: Tokens,
    consent_at: datetime,
) -> SocialAccount:
    """Add the account, or renew it if it was connected before."""
    values = {
        "username": account.username and account.username[:255],
        "status": AccountStatus.CONNECTED,
        "access_token": tokens.access_token,
        "refresh_token": tokens.refresh_token,
        "token_expires_at": tokens.expires_at,
        "scopes": tokens.scopes,
        "data_consent_at": consent_at,
    }
    id = await session.scalar(
        insert(SocialAccount)
        .values(
            creator_profile_id=profile_id,
            platform=platform,
            platform_account_id=account.id,
            **values,
        )
        .on_conflict_do_update(
            constraint="uq_social_accounts_creator_account",
            set_=values | {"updated_at": func.clock_timestamp()},
        )
        .returning(SocialAccount.id)
    )
    await session.commit()
    return await session.get_one(SocialAccount, id, options=WITHOUT_TOKENS)


async def read_credentials(
    session: AsyncSession, account_id: UUID
) -> Credentials | None:
    """Return None if the account was disconnected."""
    version = await session.scalar(
        select(SocialAccount.updated_at).where(SocialAccount.id == account_id)
    )
    if version is None:
        return None
    try:
        row = (
            await session.execute(
                select(
                    SocialAccount.access_token,
                    SocialAccount.refresh_token,
                    SocialAccount.token_expires_at,
                    SocialAccount.scopes,
                ).where(SocialAccount.id == account_id)
            )
        ).one_or_none()
    except InvalidToken:
        logger.error("Tokens cannot be decrypted", extra={"account_id": account_id})
        row = None
    if row is None or row.access_token is None or row.token_expires_at is None:
        return Credentials(None, version)
    tokens = Tokens(
        row.access_token, row.refresh_token, row.token_expires_at, row.scopes
    )
    return Credentials(tokens, version)


async def save_tokens(
    session: AsyncSession, account_id: UUID, version: datetime, tokens: Tokens
) -> None:
    await _update(
        session,
        account_id,
        version,
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        token_expires_at=tokens.expires_at,
        scopes=tokens.scopes,
    )


async def mark_expired(session: AsyncSession, account_id: UUID, version: datetime) -> None:
    """Forget tokens that the platform refuses. The time of their end stays, because
    the data must be deleted some time after it: see app/analytics/maintenance.py."""
    await _update(
        session,
        account_id,
        version,
        status=AccountStatus.EXPIRED,
        access_token=None,
        refresh_token=None,
    )
    logger.info("Access to an account ended", extra={"account_id": account_id})


async def disconnect(session: AsyncSession, profile_id: UUID, account_id: UUID) -> bool:
    """Delete the account and everything that came from it. Returns False if it does not
    exist, or belongs to another creator."""
    account = await session.scalar(
        select(SocialAccount.id)
        .where(
            SocialAccount.id == account_id,
            SocialAccount.creator_profile_id == profile_id,
        )
        # Waits for an analysis that is just saving its results, to delete them too.
        .with_for_update()
    )
    if account is None:
        return False
    await remove_platform_data(session, account_id)
    await session.execute(delete(SocialAccount).where(SocialAccount.id == account_id))
    await session.commit()
    logger.info("Account disconnected", extra={"account_id": account_id})
    return True


async def remove_platform_data(session: AsyncSession, account_id: UUID) -> None:
    """Delete what the platform gave us about the account. Does not commit."""
    await remove_content(session, ContentItem.social_account_id == account_id)
    reports = await session.scalars(
        select(ResearchReport)
        .where(ResearchReport.sources.contains([{"account_id": str(account_id)}]))
        .with_for_update()
    )
    for report in reports:
        report.sources = [
            without_data(source)
            if source.get("account_id") == str(account_id)
            else source
            for source in report.sources
        ]
    await session.flush()


async def remove_content(session: AsyncSession, condition: ColumnElement[bool]) -> None:
    """Delete imported content with its metrics. Does not commit.

    Content that the creator worked on here is theirs. It stays, without its metrics and
    its connection to the platform.
    """
    ids = select(ContentItem.id).where(
        ContentItem.platform_content_id.is_not(None), condition
    )
    await session.execute(
        delete(ContentMetric).where(ContentMetric.content_item_id.in_(ids))
    )
    await session.execute(
        delete(ContentItem).where(
            ContentItem.id.in_(ids),
            ContentItem.body.is_(None),
            ContentItem.campaign_id.is_(None),
            ~exists().where(ContentAsset.content_item_id == ContentItem.id),
        )
    )
    await session.execute(
        update(ContentItem)
        .where(ContentItem.id.in_(ids))
        .values(platform_content_id=None)
        .execution_options(synchronize_session=False)
    )


async def _update(
    session: AsyncSession, account_id: UUID, version: datetime, **values: object
) -> None:
    await session.execute(
        update(SocialAccount)
        .where(SocialAccount.id == account_id, SocialAccount.updated_at == version)
        .values(**values)
    )
    await session.commit()
