"""Deletes platform data that we may not keep any longer.

YouTube's policies require checking every 30 days that the creator's authorization is
still valid, and that the content still exists. What cannot be confirmed in time is
deleted. The same is done for Instagram once the access has ended.
"""

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.analytics.exceptions import AnalyticsError
from app.analytics.service import AnalyticsService
from app.models import ContentItem, SocialAccount
from app.models.enums import AccountStatus, Platform
from app.services import social_accounts

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 60 * 60.0
# The days between the two leave time to repeat a check that failed.
CHECK_AFTER = timedelta(days=24)
DELETE_AFTER = timedelta(days=28)
ACCOUNTS_PER_RUN = 50

# Every analysis renews the access to YouTube, so the end of the last token shows when
# that worked for the last time.
MUST_CHECK_CONTENT = Platform.YOUTUBE


def _unconfirmed(age: timedelta) -> ColumnElement[bool]:
    return SocialAccount.token_expires_at < func.now() - age


def _stale_content(age: timedelta) -> ColumnElement[bool]:
    return and_(
        ContentItem.social_account_id == SocialAccount.id,
        ContentItem.platform == MUST_CHECK_CONTENT,
        ContentItem.platform_content_id.is_not(None),
        ContentItem.updated_at < func.now() - age,
    )


async def maintain_accounts(
    service: AnalyticsService, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """Several workers can do this at once: they would only do the same twice."""
    async with session_factory() as session:
        accounts = list(
            await session.scalars(
                select(SocialAccount)
                .where(
                    SocialAccount.platform == MUST_CHECK_CONTENT,
                    SocialAccount.status == AccountStatus.CONNECTED,
                    or_(
                        _unconfirmed(CHECK_AFTER),
                        select(ContentItem.id)
                        .where(_stale_content(CHECK_AFTER))
                        .exists(),
                    ),
                )
                .options(*social_accounts.WITHOUT_TOKENS)
                .order_by(SocialAccount.token_expires_at)
                .limit(ACCOUNTS_PER_RUN)
            )
        )
    for account in accounts:
        try:
            await _check(service, session_factory, account)
        except AnalyticsError as error:
            logger.warning(
                "Account could not be checked",
                extra={"account_id": account.id, "error": type(error).__name__},
            )
    await _delete_unconfirmed(session_factory)


async def _check(
    service: AnalyticsService,
    session_factory: async_sessionmaker[AsyncSession],
    account: SocialAccount,
) -> None:
    async with session_factory() as session:
        ids = list(
            await session.scalars(
                select(ContentItem.platform_content_id)
                .join(SocialAccount, ContentItem.social_account_id == SocialAccount.id)
                .where(SocialAccount.id == account.id, _stale_content(CHECK_AFTER))
            )
        )
    titles = await service.recheck(account, ids)
    of_account = ContentItem.social_account_id == account.id
    async with session_factory() as session:
        for id, title in titles.items():
            await session.execute(
                update(ContentItem)
                .where(of_account, ContentItem.platform_content_id == id)
                .values(title=title[:500])
            )
        gone = set(ids) - set(titles)
        await social_accounts.remove_content(
            session, and_(of_account, ContentItem.platform_content_id.in_(gone))
        )
        await session.commit()


async def _delete_unconfirmed(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        accounts = await session.scalars(
            select(SocialAccount)
            .where(_unconfirmed(DELETE_AFTER))
            .options(*social_accounts.WITHOUT_TOKENS)
            .limit(ACCOUNTS_PER_RUN)
            .with_for_update(skip_locked=True)
        )
        for account in accounts:
            await social_accounts.remove_platform_data(session, account.id)
            # Null also marks it as done.
            account.token_expires_at = None
            account.username = None
            account.status = AccountStatus.EXPIRED
            logger.info("Unconfirmed data deleted", extra={"account_id": account.id})
        stale = (
            select(ContentItem.id)
            .join(SocialAccount, ContentItem.social_account_id == SocialAccount.id)
            .where(_stale_content(DELETE_AFTER))
        )
        await social_accounts.remove_content(session, ContentItem.id.in_(stale))
        await session.commit()


async def maintain_regularly(
    service: AnalyticsService, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """Runs until it is cancelled. Waits first, because the application must start
    without a database."""
    while True:
        await asyncio.sleep(INTERVAL_SECONDS)
        try:
            await maintain_accounts(service, session_factory)
        except Exception as error:  # The next time may work.
            logger.error(
                "Accounts were not maintained", extra={"error": type(error).__name__}
            )
