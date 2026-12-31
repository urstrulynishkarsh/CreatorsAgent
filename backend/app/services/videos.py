"""Uploaded videos in the database, and what their analyses found.

A video is a content item with a file. Every function takes the id of the current user's
profile, and finds nothing of others.

The file is deleted before its row. If something fails in between, the row still says that
there is something to delete, and doing it again finishes it.
"""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Select, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager

from app.models import (
    AgentRun,
    ContentAsset,
    ContentItem,
    CreatorProfile,
    VideoAnalysis,
)
from app.models.enums import (
    AssetType,
    ContentStatus,
    ContentType,
    Platform,
    RunStatus,
)
from app.services.agent_runs import WORKFLOW, LeaseLostError
from app.services.research_reports import lock_attempt
from app.video.exceptions import VideoNotFoundError
from app.video.schemas import VideoInfo
from app.video.storage import LocalStorage

logger = logging.getLogger(__name__)

CONTENT_TYPES = {
    Platform.YOUTUBE: ContentType.VIDEO,
    Platform.INSTAGRAM: ContentType.REEL,
}


def _videos_of(profile_id: UUID, *columns: Any) -> Select[Any]:
    return (
        select(*columns)
        .select_from(ContentAsset)
        .join(ContentItem, ContentItem.id == ContentAsset.content_item_id)
        .where(
            ContentItem.creator_profile_id == profile_id,
            ContentAsset.asset_type == AssetType.VIDEO,
            # Only uploads have it.
            ContentAsset.media_info.is_not(None),
        )
    )


async def create_video(
    session: AsyncSession,
    profile_id: UUID,
    *,
    platform: Platform,
    title: str | None,
    address: str,
    mime_type: str,
    size_bytes: int,
    info: VideoInfo,
) -> ContentAsset:
    asset = ContentAsset(
        content_item=ContentItem(
            creator_profile_id=profile_id,
            platform=platform,
            content_type=CONTENT_TYPES[platform],
            status=ContentStatus.DRAFT,
            title=title,
        ),
        asset_type=AssetType.VIDEO,
        storage_uri=address,
        mime_type=mime_type,
        size_bytes=size_bytes,
        duration_seconds=info.duration_seconds,
        media_info=info.model_dump(mode="json"),
    )
    session.add(asset)
    await session.commit()
    return asset


async def get_video(
    session: AsyncSession, profile_id: UUID, asset_id: UUID
) -> ContentAsset | None:
    return await session.scalar(
        _videos_of(profile_id, ContentAsset)
        .where(ContentAsset.id == asset_id)
        .options(contains_eager(ContentAsset.content_item))
    )


async def list_videos(
    session: AsyncSession, profile_id: UUID, *, limit: int, offset: int
) -> tuple[Sequence[ContentAsset], int]:
    """Return one page, most recent first, and the number of all."""
    total = await session.scalar(_videos_of(profile_id, func.count()))
    page = await session.scalars(
        _videos_of(profile_id, ContentAsset)
        .options(contains_eager(ContentAsset.content_item))
        # The id keeps the order stable between videos of the same moment.
        .order_by(ContentAsset.created_at.desc(), ContentAsset.id)
        .limit(limit)
        .offset(offset)
    )
    return page.all(), total


async def used_bytes(session: AsyncSession, profile_id: UUID) -> int:
    total = await session.scalar(
        _videos_of(profile_id, func.coalesce(func.sum(ContentAsset.size_bytes), 0))
    )
    return int(total)


async def give_consent(
    session: AsyncSession, profile_id: UUID, asset_id: UUID, services: list[str]
) -> None:
    """Remember that the creator agreed to these services. Earlier ones stay."""
    asset = await get_video(session, profile_id, asset_id)
    if asset is None:
        raise VideoNotFoundError
    asset.consented_services = sorted({*asset.consented_services, *services})
    asset.consented_at = datetime.now(UTC)
    await session.commit()


async def is_being_analyzed(
    session: AsyncSession, profile_id: UUID, asset_id: UUID, agent_name: str
) -> bool:
    running = await session.scalar(
        select(AgentRun.id)
        .where(
            AgentRun.creator_profile_id == profile_id,
            AgentRun.agent_name == WORKFLOW,
            AgentRun.parent_run_id.is_(None),
            AgentRun.status == RunStatus.RUNNING,
            AgentRun.input["asset_id"].astext == str(asset_id),
            AgentRun.input["agent_name"].astext == agent_name,
        )
        .limit(1)
    )
    return running is not None


async def save_analysis(session: AsyncSession, run_id: UUID, **values: Any) -> None:
    """Save the analysis of a running attempt. It replaces the agent's earlier one."""
    if not await lock_attempt(session, run_id):
        raise LeaseLostError
    # Deleting the video has to wait, or was faster.
    asset = await session.scalar(
        select(ContentAsset.id)
        .where(ContentAsset.id == values["content_asset_id"])
        .with_for_update(key_share=True, read=True)
    )
    if asset is None:
        raise VideoNotFoundError("The video was deleted in the meantime.")
    statement = insert(VideoAnalysis).values(agent_run_id=run_id, **values)
    replaced = {name: statement.excluded[name] for name in ("agent_run_id", *values)}
    # As if the old one had been deleted.
    replaced |= {"created_at": func.now(), "updated_at": func.now()}
    await session.execute(
        statement.on_conflict_do_update(
            constraint="uq_video_analyses_content_asset_id_agent_name", set_=replaced
        )
    )
    await session.commit()


async def get_analysis(
    session: AsyncSession, profile_id: UUID, asset_id: UUID, agent_name: str
) -> VideoAnalysis | None:
    return await session.scalar(
        select(VideoAnalysis)
        .join(ContentAsset, ContentAsset.id == VideoAnalysis.content_asset_id)
        .join(ContentItem, ContentItem.id == ContentAsset.content_item_id)
        .where(
            ContentItem.creator_profile_id == profile_id,
            ContentAsset.id == asset_id,
            VideoAnalysis.agent_name == agent_name,
        )
    )


async def delete_video(
    session: AsyncSession, storage: LocalStorage, profile_id: UUID, asset_id: UUID
) -> bool:
    """Delete the file and everything that was found in it. Returns False if there is no
    such video."""
    asset = await session.scalar(
        _videos_of(profile_id, ContentAsset)
        .where(ContentAsset.id == asset_id)
        .with_for_update(of=ContentAsset)
    )
    if asset is None:
        return False
    await storage.delete(asset.storage_uri)
    await session.execute(delete(ContentAsset).where(ContentAsset.id == asset_id))
    # The item was made by the upload. It stays if it has become more than that.
    others = select(ContentAsset.id).where(
        ContentAsset.content_item_id == ContentItem.id
    )
    await session.execute(
        delete(ContentItem).where(
            ContentItem.id == asset.content_item_id,
            ContentItem.body.is_(None),
            ContentItem.campaign_id.is_(None),
            ContentItem.platform_content_id.is_(None),
            ~others.exists(),
        ),
        execution_options={"synchronize_session": False},
    )
    await session.commit()
    logger.info("Video deleted", extra={"asset_id": asset_id})
    return True


async def delete_all_files(
    session: AsyncSession, storage: LocalStorage, user_id: UUID
) -> None:
    """Delete the files of all of a user's videos. Does not commit.

    Call this before deleting the profile, in the same transaction: the foreign keys
    delete the rows, which are needed to find the files.
    """
    # New videos have to wait for this lock, and then find no profile any more.
    profile_id = await session.scalar(
        select(CreatorProfile.id)
        .where(CreatorProfile.user_id == user_id)
        .with_for_update()
    )
    if profile_id is None:
        return
    addresses = await session.scalars(_videos_of(profile_id, ContentAsset.storage_uri))
    for address in addresses:
        await storage.delete(address)
