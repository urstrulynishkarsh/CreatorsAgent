"""The current user's creator profile, and what the system remembers about them."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies import CurrentUserDep, SessionDep, VideosDep
from app.errors import error_docs
from app.models import CreatorProfile
from app.models.enums import MemoryKind, MemoryStatus
from app.schemas.agents import CreatorMemoryRead
from app.schemas.creator_input import (
    CreatorMemoryCreate,
    CreatorMemoryPage,
    CreatorMemoryUpdate,
    CreatorProfileWrite,
)
from app.schemas.creators import CreatorProfileRead
from app.services import memories, profiles, videos

router = APIRouter(prefix="/creator", tags=["creator"], responses=error_docs(401, 503))


def profile_not_found() -> HTTPException:
    return HTTPException(
        status.HTTP_404_NOT_FOUND, "You do not have a creator profile yet."
    )


def memory_not_found() -> HTTPException:
    # Also the answer for another creator's memory, so as not to reveal it.
    return HTTPException(status.HTTP_404_NOT_FOUND, "Memory not found.")


async def get_current_profile(
    user: CurrentUserDep, session: SessionDep
) -> CreatorProfile:
    profile = await profiles.get_profile(session, user.id)
    if profile is None:
        raise profile_not_found()
    return profile


CurrentProfileDep = Annotated[CreatorProfile, Depends(get_current_profile)]


@router.post(
    "/profile",
    summary="Create your profile",
    status_code=status.HTTP_201_CREATED,
    responses=error_docs(409, 422),
)
async def create_profile(
    body: CreatorProfileWrite, user: CurrentUserDep, session: SessionDep
) -> CreatorProfileRead:
    try:
        profile = await profiles.create_profile(session, user.id, body)
    except profiles.ProfileExistsError:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "You already have a creator profile."
        ) from None
    return CreatorProfileRead.model_validate(profile)


@router.get("/profile", summary="Your profile", responses=error_docs(404))
async def read_profile(profile: CurrentProfileDep) -> CreatorProfileRead:
    return CreatorProfileRead.model_validate(profile)


@router.put(
    "/profile", summary="Replace your profile", responses=error_docs(404, 422)
)
async def replace_profile(
    body: CreatorProfileWrite, user: CurrentUserDep, session: SessionDep
) -> CreatorProfileRead:
    """Send the whole profile: optional fields that are left out become empty."""
    profile = await profiles.replace_profile(session, user.id, body)
    if profile is None:
        raise profile_not_found()
    return CreatorProfileRead.model_validate(profile)


@router.delete(
    "/profile",
    summary="Delete your profile and everything in it",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_docs(404),
)
async def delete_profile(
    user: CurrentUserDep, session: SessionDep, service: VideosDep
) -> None:
    """Permanently delete the profile with its memories, content, uploaded videos,
    campaigns, and connected accounts. The user account stays."""
    await videos.delete_all_files(session, service.storage, user.id)
    if not await profiles.delete_profile(session, user.id):
        raise profile_not_found()


@router.post(
    "/memories",
    summary="Save a memory",
    status_code=status.HTTP_201_CREATED,
    responses=error_docs(404, 422),
)
async def create_memory(
    body: CreatorMemoryCreate, profile: CurrentProfileDep, session: SessionDep
) -> CreatorMemoryRead:
    memory = await memories.create_memory(session, profile.id, body)
    return CreatorMemoryRead.model_validate(memory)


@router.get(
    "/memories",
    summary="List and search memories, most recent first",
    responses=error_docs(404, 422),
)
async def list_memories(
    profile: CurrentProfileDep,
    session: SessionDep,
    kind: MemoryKind | None = None,
    memory_status: Annotated[
        MemoryStatus, Query(alias="status")
    ] = MemoryStatus.ACTIVE,
    q: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=200,
            pattern=r"^[^\x00]+$",
            description="Text to find anywhere in the content, ignoring case",
        ),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> CreatorMemoryPage:
    items, total = await memories.list_memories(
        session,
        profile.id,
        kind=kind,
        status=memory_status,
        search=q,
        limit=limit,
        offset=offset,
    )
    return CreatorMemoryPage(
        items=[CreatorMemoryRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/memories/{memory_id}", summary="One memory", responses=error_docs(404, 422))
async def read_memory(
    memory_id: UUID, profile: CurrentProfileDep, session: SessionDep
) -> CreatorMemoryRead:
    memory = await memories.get_memory(session, profile.id, memory_id)
    if memory is None:
        raise memory_not_found()
    return CreatorMemoryRead.model_validate(memory)


@router.patch(
    "/memories/{memory_id}",
    summary="Correct, archive, or restore a memory",
    responses=error_docs(404, 422),
)
async def update_memory(
    memory_id: UUID,
    body: CreatorMemoryUpdate,
    profile: CurrentProfileDep,
    session: SessionDep,
) -> CreatorMemoryRead:
    memory = await memories.update_memory(session, profile.id, memory_id, body)
    if memory is None:
        raise memory_not_found()
    return CreatorMemoryRead.model_validate(memory)


@router.delete(
    "/memories/{memory_id}",
    summary="Permanently delete a memory",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_docs(404, 422),
)
async def delete_memory(
    memory_id: UUID, profile: CurrentProfileDep, session: SessionDep
) -> None:
    """Remove it for good. To keep it but stop using it, archive it instead."""
    if not await memories.delete_memory(session, profile.id, memory_id):
        raise memory_not_found()
