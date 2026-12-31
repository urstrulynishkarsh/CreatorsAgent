"""Connecting YouTube and Instagram accounts, and disconnecting them.

1. The creator agrees to the analysis with POST /accounts/{platform}/connect.
2. Their browser opens the returned address, where they agree on the platform.
3. The platform sends the browser back to /accounts/{platform}/callback.

The browser cannot send our access token in the third step, so the cookie from the first
one identifies it: see app/analytics/oauth.py.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, HTTPException, Query, Response, status

from app.analytics.oauth import LIFETIME_SECONDS
from app.api.creator import CurrentProfileDep
from app.config import Settings
from app.dependencies import (
    AnalyticsDep,
    InfrastructureDep,
    SessionDep,
    SettingsDep,
    limit_rate,
)
from app.errors import error_docs
from app.models.enums import Platform
from app.schemas.analytics import ConnectionStart, ConnectRequest, DisconnectResult
from app.schemas.creators import SocialAccountRead
from app.services import social_accounts
from app.services.rate_limit import RateLimit

CONNECT_PER_HOUR = RateLimit("connect-account", attempts=20, window_seconds=60 * 60)

COOKIE = "creatoros_connection"
COOKIE_PATH = "/api/v1/accounts"

router = APIRouter(
    prefix="/accounts", tags=["accounts"], responses=error_docs(422, 503)
)


@router.get("", summary="Your connected accounts", responses=error_docs(401, 404))
async def list_accounts(
    profile: CurrentProfileDep, session: SessionDep
) -> list[SocialAccountRead]:
    """With the status `expired`, the account must be connected again."""
    accounts = await social_accounts.list_accounts(session, profile.id)
    return [SocialAccountRead.model_validate(account) for account in accounts]


@router.post(
    "/{platform}/connect",
    summary="Start connecting an account",
    responses=error_docs(401, 404, 429),
)
async def connect(
    platform: Platform,
    body: ConnectRequest,
    profile: CurrentProfileDep,
    response: Response,
    settings: SettingsDep,
    infrastructure: InfrastructureDep,
    analytics: AnalyticsDep,
) -> ConnectionStart:
    """Open `authorization_url` in the same browser. This also renews the access to an
    account that is already connected."""
    await limit_rate(infrastructure, CONNECT_PER_HOUR, str(profile.user_id))
    connection = await analytics.start_connection(profile.user_id, platform)
    response.set_cookie(
        COOKIE, connection.browser_key, max_age=LIFETIME_SECONDS, **_cookie(settings)
    )
    response.headers["Cache-Control"] = "no-store"
    return ConnectionStart(
        authorization_url=connection.authorization_url, expires_in=LIFETIME_SECONDS
    )


@router.get(
    "/{platform}/callback",
    summary="Finish connecting an account",
    responses=error_docs(400, 502),
)
async def callback(
    platform: Platform,
    response: Response,
    settings: SettingsDep,
    analytics: AnalyticsDep,
    state: Annotated[str, Query(min_length=1, max_length=200)],
    code: Annotated[str | None, Query(max_length=4000)] = None,
    browser_key: Annotated[str | None, Cookie(alias=COOKIE)] = None,
) -> SocialAccountRead:
    """Only the platforms send browsers here. Without a `code`, access was denied."""
    # Instagram appends this to its codes.
    code = code and code.removesuffix("#_")
    account = await analytics.finish_connection(platform, state, browser_key, code)
    response.delete_cookie(COOKIE, **_cookie(settings))
    response.headers["Cache-Control"] = "no-store"
    # The address of this page has the code.
    response.headers["Referrer-Policy"] = "no-referrer"
    return SocialAccountRead.model_validate(account)


@router.delete(
    "/{account_id}",
    summary="Disconnect an account and delete its data",
    responses=error_docs(401, 404),
)
async def disconnect(
    account_id: UUID,
    profile: CurrentProfileDep,
    session: SessionDep,
    analytics: AnalyticsDep,
) -> DisconnectResult:
    """Permanently delete the account's tokens, imported content, and metrics, and its
    data in reports. Then end our access on the platform, if it allows that."""
    profile_id = profile.id
    # The platform can be slow, and must not keep a database connection waiting.
    await session.close()
    is_revoked = await analytics.disconnect(profile_id, account_id)
    if is_revoked is None:
        # Also the answer for another creator's account, so as not to reveal it.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Account not found.")
    return DisconnectResult(access_revoked=is_revoked)


def _cookie(settings: Settings) -> dict[str, object]:
    return {
        "path": COOKIE_PATH,
        "httponly": True,
        # Not "strict": the browser comes from the platform's site.
        "samesite": "lax",
        "secure": settings.is_deployed,
    }
