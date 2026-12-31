"""What the system remembers about a creator.

Every function takes the id of a profile and touches only that profile's memories.
Take it from the current user's profile, never from the request. A memory of another
creator is treated exactly like one that does not exist.
"""

import logging
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.models import CreatorMemory
from app.models.enums import MemoryKind, MemorySource, MemoryStatus
from app.schemas.creator_input import CreatorMemoryCreate, CreatorMemoryUpdate
from app.services.embeddings import Embedder

logger = logging.getLogger(__name__)


def _memories_of(profile_id: UUID) -> Select[tuple[CreatorMemory]]:
    return (
        select(CreatorMemory)
        .where(CreatorMemory.creator_profile_id == profile_id)
        # Large, and only the database needs it.
        .options(defer(CreatorMemory.embedding))
    )


async def create_memory(
    session: AsyncSession, profile_id: UUID, data: CreatorMemoryCreate
) -> CreatorMemory:
    """Save something that the creator said about themselves."""
    memory = CreatorMemory(
        creator_profile_id=profile_id,
        source=MemorySource.CREATOR,
        **data.model_dump(),
    )
    session.add(memory)
    await session.commit()
    logger.info(
        "Memory created", extra={"profile_id": profile_id, "memory_id": memory.id}
    )
    return memory


async def get_memory(
    session: AsyncSession, profile_id: UUID, memory_id: UUID
) -> CreatorMemory | None:
    return await session.scalar(
        _memories_of(profile_id).where(CreatorMemory.id == memory_id)
    )


async def list_memories(
    session: AsyncSession,
    profile_id: UUID,
    *,
    kind: MemoryKind | None = None,
    status: MemoryStatus | None = MemoryStatus.ACTIVE,
    search: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[Sequence[CreatorMemory], int]:
    """Return one page, most recent first, and the number of matches on all pages.

    Archived memories are left out unless asked for. A status of None means any.
    `search` finds text anywhere in the content, ignoring case.
    """
    query = _memories_of(profile_id)
    if kind is not None:
        query = query.where(CreatorMemory.kind == kind)
    if status is not None:
        query = query.where(CreatorMemory.status == status)
    if search is not None:
        # autoescape makes % and _ ordinary characters.
        query = query.where(CreatorMemory.content.icontains(search, autoescape=True))

    total = await session.scalar(query.with_only_columns(func.count()))
    page = await session.scalars(
        # The id keeps the order stable between memories of the same moment.
        query.order_by(CreatorMemory.created_at.desc(), CreatorMemory.id)
        .limit(limit)
        .offset(offset)
    )
    return page.all(), total


async def search_similar(
    session: AsyncSession,
    profile_id: UUID,
    text: str,
    embedder: Embedder,
    *,
    limit: int = 10,
) -> Sequence[CreatorMemory]:
    """Return the active memories closest in meaning to the text, closest first.

    Nothing calls this yet. Memories without an embedding from the same model are
    not found, and nothing computes embeddings until a model is chosen.
    """
    vector = await embedder.embed(text)
    memories = await session.scalars(
        _memories_of(profile_id)
        .where(
            CreatorMemory.status == MemoryStatus.ACTIVE,
            CreatorMemory.embedding_model == embedder.model,
        )
        .order_by(CreatorMemory.embedding.cosine_distance(vector))
        .limit(limit)
    )
    return memories.all()


async def update_memory(
    session: AsyncSession,
    profile_id: UUID,
    memory_id: UUID,
    data: CreatorMemoryUpdate,
) -> CreatorMemory | None:
    """Change the given fields. Returns None if the memory does not exist."""
    changes = data.model_dump(exclude_unset=True)
    if "content" in changes:
        # The old embedding describes the old text.
        changes |= {"embedding": None, "embedding_model": None}
    memory = await session.scalar(
        update(CreatorMemory)
        .where(
            CreatorMemory.id == memory_id,
            CreatorMemory.creator_profile_id == profile_id,
        )
        .values(**changes)
        .returning(CreatorMemory)
    )
    await session.commit()
    return memory


async def delete_memory(
    session: AsyncSession, profile_id: UUID, memory_id: UUID
) -> bool:
    """Remove the memory for good. Returns False if it does not exist."""
    deleted = await session.scalar(
        delete(CreatorMemory)
        .where(
            CreatorMemory.id == memory_id,
            CreatorMemory.creator_profile_id == profile_id,
        )
        .returning(CreatorMemory.id)
    )
    await session.commit()
    if deleted is None:
        return False
    logger.info(
        "Memory deleted", extra={"profile_id": profile_id, "memory_id": memory_id}
    )
    return True
