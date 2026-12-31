"""Turns every error into the same JSON body, without leaking internals."""

import logging
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.agents import exceptions as workflow
from app.analytics import exceptions as analytics
from app.llm import exceptions as llm
from app.schemas.errors import ErrorBody, ErrorDetail, ErrorResponse
from app.video import exceptions as video

logger = logging.getLogger(__name__)

# Problems with our key or settings are not the client's fault, hence 503.
LLM_ERROR_STATUS: dict[type[llm.LLMError], int] = {
    llm.LLMModelNotAllowedError: 400,
    llm.LLMInvalidRequestError: 400,
    llm.LLMInvalidOutputError: 502,
    llm.LLMOutputTooLongError: 502,
    llm.LLMNotConfiguredError: 503,
    llm.LLMAccountError: 503,
    llm.LLMModelNotFoundError: 503,
    llm.LLMRateLimitError: 503,
    llm.LLMUnavailableError: 503,
    llm.LLMTimeoutError: 504,
}


# Only where a request uses a platform directly. In a workflow, they end the agent.
ANALYTICS_ERROR_STATUS: dict[type[analytics.AnalyticsError], int] = {
    analytics.AccountNotConnectedError: 400,
    analytics.MissingPermissionError: 400,
    analytics.NotEligibleError: 400,
    analytics.AuthorizationExpiredError: 400,
    analytics.AnalyticsNotConfiguredError: 503,
    analytics.AnalyticsLimitError: 503,
    analytics.AnalyticsUnavailableError: 503,
}

# Only where a request uploads or reads a video. In a workflow, they end the agent.
VIDEO_ERROR_STATUS: dict[type[video.VideoError], int] = {
    video.UploadInterruptedError: 400,
    video.VideoConsentError: 403,
    video.VideoNotFoundError: 404,
    video.VideoTooLargeError: 413,
    video.VideoTypeError: 415,
    video.InvalidVideoError: 422,
    video.VideoNotConfiguredError: 503,
    video.VideoStorageError: 503,
}

WORKFLOW_ERROR_STATUS: dict[type[workflow.WorkflowError], int] = {
    workflow.ProfileRequiredError: 404,
    workflow.WorkflowNotFoundError: 404,
    workflow.WorkflowConflictError: 409,
    workflow.WorkflowUnavailableError: 503,
}


def error_docs(*codes: int) -> dict[int | str, dict[str, Any]]:
    """Describe a route's error responses, for its `responses` argument."""
    return {code: {"model": ErrorResponse} for code in codes}


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: list[ErrorDetail] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    body = ErrorResponse(
        error=ErrorBody(code=code, message=message, details=details or [])
    )
    return JSONResponse(body.model_dump(), status_code=status_code, headers=headers)


async def handle_http_exception(_: Request, error: HTTPException) -> JSONResponse:
    """Handle HTTPException, including the router's own 404 and 405."""
    return error_response(
        error.status_code,
        code=HTTPStatus(error.status_code).name.lower(),
        message=str(error.detail),
        headers=error.headers,
    )


async def handle_validation_error(
    _: Request, error: RequestValidationError
) -> JSONResponse:
    """List the invalid fields. The rejected values are left out on purpose."""
    return error_response(
        422,
        code="validation_error",
        message="The request is invalid.",
        details=[
            ErrorDetail(field=".".join(map(str, item["loc"])), message=item["msg"])
            for item in error.errors()
        ],
    )


async def handle_database_unavailable(
    request: Request, error: Exception
) -> JSONResponse:
    """Return 503 when PostgreSQL cannot be reached or has no free connection."""
    logger.error(
        "Database unavailable",
        extra={"method": request.method, "path": request.url.path},
        exc_info=error,
    )
    return error_response(
        503,
        code="service_unavailable",
        message="The database is temporarily unavailable.",
    )


def llm_error_body(error: llm.LLMError) -> tuple[int, ErrorBody]:
    """Return the HTTP status and body. The details are already in the log."""
    status = LLM_ERROR_STATUS.get(type(error), 502)
    code = HTTPStatus(status).name.lower()
    return status, ErrorBody(code=code, message=error.message)


async def handle_llm_error(_: Request, error: llm.LLMError) -> JSONResponse:
    status, body = llm_error_body(error)
    return error_response(status, code=body.code, message=body.message)


async def handle_workflow_error(
    _: Request, error: workflow.WorkflowError
) -> JSONResponse:
    status = WORKFLOW_ERROR_STATUS.get(type(error), 500)
    code = HTTPStatus(status).name.lower()
    return error_response(status, code=code, message=error.message)


async def handle_analytics_error(
    _: Request, error: analytics.AnalyticsError
) -> JSONResponse:
    status = ANALYTICS_ERROR_STATUS.get(type(error), 502)
    code = HTTPStatus(status).name.lower()
    return error_response(status, code=code, message=error.message)


async def handle_video_error(_: Request, error: video.VideoError) -> JSONResponse:
    status = VIDEO_ERROR_STATUS.get(type(error), 500)
    # Python's name for 413 depends on its version. This is the one used below.
    code = "content_too_large" if status == 413 else HTTPStatus(status).name.lower()
    return error_response(status, code=code, message=error.message)


class UnhandledErrorMiddleware:
    """Logs unexpected exceptions and returns a generic 500.

    A handler registered for Exception would run outside CORSMiddleware, so
    browsers would block the frontend from reading the error.

    Also replaces the plain text that Starlette sends when a body is larger than a
    router's max_body_size, which no exception handler gets to see.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False
        is_replaced = False

        async def tracked_send(message: Message) -> None:
            nonlocal response_started, is_replaced
            if is_replaced:
                return  # The rest of the plain text.
            response_started = True
            if (
                message["type"] == "http.response.start"
                and message["status"] == 413
                and Headers(raw=message["headers"])
                .get("content-type", "")
                .startswith("text/plain")
            ):
                is_replaced = True
                response = error_response(
                    413,
                    code="content_too_large",
                    message="The request body is too large.",
                )
                await response(scope, receive, send)
                return
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception:
            logger.exception(
                "Unhandled error",
                extra={"method": scope["method"], "path": scope["path"]},
            )
            if response_started:
                raise  # Too late to send a different response.
            response = error_response(
                500,
                code="internal_server_error",
                message="An unexpected error occurred.",
            )
            await response(scope, receive, send)


def register_error_handling(app: FastAPI) -> None:
    """Call before adding CORSMiddleware, so that CORS wraps the 500 response."""
    app.add_exception_handler(HTTPException, handle_http_exception)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(OperationalError, handle_database_unavailable)
    app.add_exception_handler(PoolTimeoutError, handle_database_unavailable)
    app.add_exception_handler(llm.LLMError, handle_llm_error)
    app.add_exception_handler(workflow.WorkflowError, handle_workflow_error)
    app.add_exception_handler(analytics.AnalyticsError, handle_analytics_error)
    app.add_exception_handler(video.VideoError, handle_video_error)
    app.add_middleware(UnhandledErrorMiddleware)
