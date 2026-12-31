"""The current user's videos, and what an analysis found in them.

An analysis is a workflow: see app/api/workflows.py for following it.
"""

from collections.abc import AsyncIterator
from typing import Annotated
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from pydantic import TypeAdapter, ValidationError
from starlette.requests import ClientDisconnect

from app.api.creator import CurrentProfileDep
from app.api.llm import UserIdDep
from app.api.workflows import MAX_BODY_BYTES, limit_starts
from app.dependencies import (
    InfrastructureDep,
    SessionDep,
    VideosDep,
    WorkflowsDep,
    limit_rate,
)
from app.errors import error_docs
from app.models import ContentAsset
from app.models.enums import Platform
from app.schemas.creator_input import line
from app.schemas.video import (
    VideoAgentName,
    VideoAnalysisRead,
    VideoAnalysisRequest,
    VideoOptions,
    VideoPage,
    VideoRead,
)
from app.schemas.workflows import WorkflowRequest, WorkflowResult
from app.services import videos as store
from app.services.rate_limit import RateLimit
from app.video.exceptions import UploadInterruptedError, VideoNotFoundError

UPLOADS_PER_HOUR = RateLimit("video-upload", attempts=30, window_seconds=60 * 60)

TITLE: TypeAdapter[str] = TypeAdapter(Annotated[str, line(500)])

router = APIRouter(
    prefix="/videos", tags=["videos"], responses=error_docs(401, 404, 422, 503)
)


def _read(asset: ContentAsset) -> VideoRead:
    item = asset.content_item
    return VideoRead(
        id=asset.id,
        content_item_id=item.id,
        title=item.title,
        platform=item.platform,
        content_type=item.content_type,
        mime_type=asset.mime_type,
        size_bytes=asset.size_bytes,
        info=asset.media_info,
        consented_services=asset.consented_services,
        created_at=asset.created_at,
    )


def _title(encoded: str | None) -> str | None:
    if encoded is None:
        return None
    try:
        return TITLE.validate_python(unquote(encoded, errors="strict"))
    except (UnicodeDecodeError, ValidationError):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Video-Title must be one line of percent-encoded UTF-8.",
        ) from None


async def _pieces(request: Request) -> AsyncIterator[bytes]:
    try:
        async for piece in request.stream():
            yield piece
    except ClientDisconnect:
        raise UploadInterruptedError from None


@router.get("/options", summary="Limits, and where an analysis sends videos")
async def options(_: UserIdDep, service: VideosDep) -> VideoOptions:
    return service.options


@router.post(
    "",
    summary="Upload a video",
    status_code=status.HTTP_201_CREATED,
    responses=error_docs(400, 413, 415, 429),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        }
    },
)
async def upload(
    request: Request,
    profile: CurrentProfileDep,
    session: SessionDep,
    infrastructure: InfrastructureDep,
    service: VideosDep,
    platform: Annotated[Platform, Query(description="Where it will be published")],
    # In a header, because addresses are logged.
    video_title: Annotated[
        str | None,
        Header(max_length=5_000, description="Percent-encoded, as by encodeURIComponent"),
    ] = None,
) -> VideoRead:
    """The body is the file itself, not a form. The type is recognized from its content,
    and its name is neither needed nor used. Nothing is analyzed yet, and the video stays
    on this server."""
    # Not a form, because FastAPI would receive the whole file before it checks who sends
    # it.
    title = _title(video_title)
    profile_id = profile.id
    user_id = profile.user_id
    # An upload can take minutes, and must not keep a database connection waiting.
    await session.close()
    await limit_rate(infrastructure, UPLOADS_PER_HOUR, str(user_id))
    length = request.headers.get("content-length", "")
    asset = await service.upload(
        profile_id,
        _pieces(request),
        platform=platform,
        title=title,
        announced_bytes=int(length) if length.isdecimal() else None,
    )
    return _read(asset)


@router.get("", summary="Your videos, most recent first")
async def list_videos(
    profile: CurrentProfileDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> VideoPage:
    items, total = await store.list_videos(session, profile.id, limit=limit, offset=offset)
    return VideoPage(
        items=[_read(item) for item in items], total=total, limit=limit, offset=offset
    )


@router.get("/{video_id}", summary="One video")
async def read(
    video_id: UUID, profile: CurrentProfileDep, session: SessionDep
) -> VideoRead:
    asset = await store.get_video(session, profile.id, video_id)
    if asset is None:
        # Also the answer for another creator's video, so as not to reveal it.
        raise VideoNotFoundError
    return _read(asset)


@router.delete(
    "/{video_id}",
    summary="Delete a video and what was found in it",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete(
    video_id: UUID, profile: CurrentProfileDep, session: SessionDep, service: VideosDep
) -> None:
    """Permanently delete the file, its transcript, and its analyses. This cannot delete
    what external services received."""
    if not await store.delete_video(session, service.storage, profile.id, video_id):
        raise VideoNotFoundError


@router.post(
    "/{video_id}/analysis",
    summary="Start analyzing a video",
    status_code=status.HTTP_202_ACCEPTED,
    # Counted together with all other workflows.
    dependencies=[Depends(limit_starts)],
    responses=error_docs(403, 409, 413, 429),
    max_body_size=MAX_BODY_BYTES,
)
async def analyze(
    video_id: UUID,
    body: VideoAnalysisRequest,
    profile: CurrentProfileDep,
    session: SessionDep,
    workflows: WorkflowsDep,
    service: VideosDep,
) -> WorkflowResult:
    """Returns at once. Ask `/api/v1/workflows/{workflow_id}` how it goes, and then for the
    analysis. Returns 403 if you have not agreed to the `external_services` in
    `/api/v1/videos/options`, and 409 while the same analysis is already running."""
    profile_id, user_id = profile.id, profile.user_id
    asset = await store.get_video(session, profile_id, video_id)
    if asset is None:
        raise VideoNotFoundError
    if await store.is_being_analyzed(session, profile_id, video_id, body.agent_name):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This video is already being analyzed."
        )
    if body.agree_to_external_processing and service.external_services:
        await store.give_consent(
            session, profile_id, video_id, service.external_services
        )
    service.check_consent(asset)
    await session.close()
    return await workflows.submit(
        user_id,
        WorkflowRequest(
            user_request=body.user_request,
            task_type="video_intelligence",
            agent_name=body.agent_name,
            asset_id=video_id,
        ),
    )


@router.get("/{video_id}/analysis", summary="What was found in a video")
async def read_analysis(
    video_id: UUID,
    profile: CurrentProfileDep,
    session: SessionDep,
    agent_name: VideoAgentName = "video_intelligence",
) -> VideoAnalysisRead:
    """The last finished analysis. `result` refers to `transcript` and `frames` by their
    `label`."""
    analysis = await store.get_analysis(session, profile.id, video_id, agent_name)
    if analysis is None:
        raise VideoNotFoundError("There is no analysis of this video.")
    return VideoAnalysisRead.model_validate(analysis)
