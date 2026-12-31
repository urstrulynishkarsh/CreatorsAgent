"""Creator profiles. Each user has at most one, always found by the user's id."""

import logging
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestration.checkpoint import delete_checkpoints
from app.models import CreatorProfile
from app.schemas.creator_input import CreatorProfileWrite

logger = logging.getLogger(__name__)


class ProfileExistsError(Exception):
    """The user already has a profile."""


async def get_profile(session: AsyncSession, user_id: UUID) -> CreatorProfile | None:
    return await session.scalar(
        select(CreatorProfile).where(CreatorProfile.user_id == user_id)
    )


async def create_profile(
    session: AsyncSession, user_id: UUID, data: CreatorProfileWrite
) -> CreatorProfile:
    # mode="json" turns the enums into the plain text that the columns hold.
    profile = CreatorProfile(user_id=user_id, **data.model_dump(mode="json"))
    session.add(profile)
    try:
        await session.commit()
    except IntegrityError as error:
        # Relying on the constraint also covers two requests at the same time.
        if error.orig.diag.constraint_name != "uq_creator_profiles_user_id":
            raise
        raise ProfileExistsError from None
    logger.info(
        "Creator profile created", extra={"user_id": user_id, "profile_id": profile.id}
    )
    return profile


async def replace_profile(
    session: AsyncSession, user_id: UUID, data: CreatorProfileWrite
) -> CreatorProfile | None:
    """Overwrite every editable field. Returns None if there is no profile."""
    profile = await session.scalar(
        update(CreatorProfile)
        .where(CreatorProfile.user_id == user_id)
        .values(**data.model_dump(mode="json"))
        .returning(CreatorProfile)
    )
    await session.commit()
    return profile


async def delete_profile(session: AsyncSession, user_id: UUID) -> bool:
    """Delete the profile and, through the foreign keys, everything belonging to it.

    The user account and the audit log stay. Returns False if there is no profile.
    Uploaded files are not in the database: call videos.delete_all_files before.
    """
    # The saved states of workflows have no foreign keys.
    await delete_checkpoints(session, user_id)
    profile_id = await session.scalar(
        delete(CreatorProfile)
        .where(CreatorProfile.user_id == user_id)
        .returning(CreatorProfile.id)
    )
    await session.commit()
    if profile_id is None:
        return False
    logger.info(
        "Creator profile deleted", extra={"user_id": user_id, "profile_id": profile_id}
    )
    return True
