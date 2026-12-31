"""Text generation with the configured language model."""

from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.dependencies import (
    CurrentUserDep,
    InfrastructureDep,
    LLMDep,
    SessionDep,
    SettingsDep,
    limit_rate,
)
from app.errors import error_docs, llm_error_body
from app.llm.exceptions import LLMError
from app.llm.schemas import LLMResponse, ProviderHealth, StreamChunk
from app.schemas.llm import (
    GenerateJSONRequest,
    GenerateJSONResponse,
    GenerateRequest,
    ModelInfo,
    ModelsResponse,
)
from app.services.rate_limit import RateLimit

GENERATE_PER_MINUTE = RateLimit("llm-minute", attempts=20, window_seconds=60)
# Bounds what one account can cost.
GENERATE_PER_DAY = RateLimit("llm-day", attempts=500, window_seconds=24 * 60 * 60)
# These cost nothing, but each one sends a request to the provider.
INFO_PER_MINUTE = RateLimit("llm-info", attempts=30, window_seconds=60)

MAX_BODY_BYTES = 512 * 1024

router = APIRouter(
    prefix="/llm",
    tags=["llm"],
    responses=error_docs(401, 429, 503),
    max_body_size=MAX_BODY_BYTES,
)


async def get_user_id(user: CurrentUserDep, session: SessionDep) -> UUID:
    """Require a login, then give the database connection back.

    A model can take a minute to answer. Keeping the connection for that long would
    leave none for other requests.
    """
    user_id = user.id
    await session.close()
    return user_id


UserIdDep = Annotated[UUID, Depends(get_user_id)]


async def limit_generation(user_id: UserIdDep, infrastructure: InfrastructureDep) -> None:
    await limit_rate(infrastructure, GENERATE_PER_MINUTE, str(user_id))
    await limit_rate(infrastructure, GENERATE_PER_DAY, str(user_id))


async def limit_info(user_id: UserIdDep, infrastructure: InfrastructureDep) -> None:
    await limit_rate(infrastructure, INFO_PER_MINUTE, str(user_id))


@router.get(
    "/health",
    summary="Can the configured model be used?",
    dependencies=[Depends(limit_info)],
)
async def health(llm: LLMDep) -> ProviderHealth:
    """Always returns 200: see `available` and `model_available`."""
    return await llm.check_provider_health()


@router.get(
    "/models",
    summary="Models that the provider offers",
    dependencies=[Depends(limit_info)],
    responses=error_docs(502, 504),
)
async def models(llm: LLMDep, settings: SettingsDep) -> ModelsResponse:
    return ModelsResponse(
        provider=settings.llm_provider,
        default_model=llm.default_model,
        models=[
            ModelInfo(name=name, allowed=llm.is_allowed(name))
            for name in await llm.list_models()
        ],
    )


@router.post(
    "/generate",
    summary="Generate text",
    dependencies=[Depends(limit_generation)],
    responses=error_docs(400, 413, 422, 502, 504),
)
async def generate(
    body: GenerateRequest, user_id: UserIdDep, llm: LLMDep
) -> LLMResponse:
    return await llm.generate_text(body.prompt, body.options(), user_id=user_id)


@router.post(
    "/generate-json",
    summary="Generate JSON that matches a schema",
    dependencies=[Depends(limit_generation)],
    responses=error_docs(400, 413, 422, 502, 504),
)
async def generate_json(
    body: GenerateJSONRequest, user_id: UserIdDep, llm: LLMDep
) -> GenerateJSONResponse:
    """Returns 502 if the model's answer does not match the schema."""
    data, response = await llm.generate_json(
        body.prompt, body.json_schema, body.options(), user_id=user_id
    )
    return GenerateJSONResponse(data=data, response=response)


@router.post(
    "/stream",
    summary="Generate text and receive it in pieces",
    dependencies=[Depends(limit_generation)],
    response_class=StreamingResponse,
    responses=error_docs(400, 413, 422, 502, 504)
    | {200: {"content": {"text/event-stream": {}}, "description": "The events"}},
)
async def stream(
    body: GenerateRequest, user_id: UserIdDep, llm: LLMDep
) -> StreamingResponse:
    """Sends server-sent events: `chunk` with a piece of text, and at the end either
    `done` with everything but the text, or `error`. An error before the first piece is
    an ordinary error response instead."""
    chunks = await llm.generate_stream(body.prompt, body.options(), user_id=user_id)
    return StreamingResponse(
        _events(chunks),
        media_type="text/event-stream",
        # Tells nginx to pass on each piece at once.
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


async def _events(chunks: AsyncIterator[StreamChunk]) -> AsyncIterator[str]:
    async with aclosing(chunks):
        try:
            async for chunk in chunks:
                if chunk.final is None:
                    yield _event("chunk", chunk, include={"text"})
                else:
                    yield _event("done", chunk.final, exclude={"text"})
        except LLMError as error:  # The status 200 was already sent.
            yield _event("error", llm_error_body(error)[1], exclude={"details"})


def _event(name: str, data: BaseModel, **fields: set[str]) -> str:
    # JSON has no line breaks here, which would end the event.
    return f"event: {name}\ndata: {data.model_dump_json(**fields)}\n\n"
