"""Registration, login, token refresh, and logout."""

from datetime import UTC, datetime
from ipaddress import IPv6Address, ip_address, ip_network
from typing import Annotated, Any

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status

from app.config import Settings
from app.dependencies import (
    CurrentUserDep,
    InfrastructureDep,
    SessionDep,
    SettingsDep,
    limit_rate,
    require_auth_configured,
)
from app.errors import error_docs
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse
from app.schemas.creators import UserRead
from app.services import auth
from app.services.rate_limit import RateLimit

REGISTER_PER_IP = RateLimit("register-ip", attempts=10, window_seconds=60 * 60)
LOGIN_PER_IP = RateLimit("login-ip", attempts=30, window_seconds=15 * 60)
# Applies to unknown emails too, so reaching it does not reveal an account.
LOGIN_PER_EMAIL = RateLimit("login-email", attempts=10, window_seconds=15 * 60)

# Browsers share cookies between all ports of localhost, hence the specific name.
REFRESH_COOKIE = "creatoros_refresh_token"
COOKIE_PATH = "/api/v1/auth"

RefreshCookie = Annotated[str | None, Cookie(alias=REFRESH_COOKIE)]


router = APIRouter(
    prefix="/auth",
    tags=["auth"],
    dependencies=[Depends(require_auth_configured)],
    responses=error_docs(503),
)


@router.post(
    "/register",
    summary="Create an account",
    status_code=status.HTTP_201_CREATED,
    responses=error_docs(409, 422, 429),
)
async def register(
    body: RegisterRequest,
    request: Request,
    session: SessionDep,
    infrastructure: InfrastructureDep,
) -> UserRead:
    """Create an account. Log in afterwards to get tokens."""
    await limit_rate(infrastructure, REGISTER_PER_IP, client_address(request))
    try:
        user = await auth.register(
            session, body.email, body.password, body.display_name
        )
    except auth.EmailTakenError:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "An account with this email already exists."
        ) from None
    return UserRead.model_validate(user)


@router.post("/login", summary="Log in", responses=error_docs(401, 422, 429))
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    infrastructure: InfrastructureDep,
) -> TokenResponse:
    """Return an access token, and set the refresh token as an HttpOnly cookie."""
    await limit_rate(infrastructure, LOGIN_PER_IP, client_address(request))
    await limit_rate(infrastructure, LOGIN_PER_EMAIL, body.email)
    try:
        tokens = await auth.login(session, settings, body.email, body.password)
    except auth.InvalidCredentialsError:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Incorrect email or password."
        ) from None
    return send_tokens(response, settings, tokens)


@router.post("/refresh", summary="Get a new access token", responses=error_docs(401))
async def refresh(
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    refresh_token: RefreshCookie = None,
) -> TokenResponse:
    """Exchange the refresh token cookie for new tokens.

    Each refresh token works once. Using one again ends the session, so clients must
    not send two refresh requests at the same time.
    """
    try:
        if refresh_token is None:
            raise auth.InvalidTokenError
        tokens = await auth.refresh(session, settings, refresh_token)
    except auth.InvalidTokenError:
        raise invalid_session() from None
    return send_tokens(response, settings, tokens)


@router.post(
    "/logout",
    summary="Log out",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_docs(401),
)
async def logout(
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    refresh_token: RefreshCookie = None,
) -> None:
    """End the session of the refresh token cookie.

    Uses the cookie, not the access token, so that it works after that has expired.
    """
    try:
        if refresh_token is None:
            raise auth.InvalidTokenError
        await auth.logout(session, refresh_token)
    except auth.InvalidTokenError:
        raise invalid_session() from None
    response.delete_cookie(REFRESH_COOKIE, **cookie_options(settings))


@router.get("/me", summary="The current user", responses=error_docs(401))
async def me(user: CurrentUserDep) -> UserRead:
    return UserRead.model_validate(user)


def cookie_options(settings: Settings) -> dict[str, Any]:
    return {
        "path": COOKIE_PATH,
        "httponly": True,  # Scripts cannot read it.
        "samesite": "strict",  # Other sites cannot make the browser send it.
        # Local development has no HTTPS, and not every browser exempts localhost.
        "secure": settings.is_deployed,
    }


def send_tokens(
    response: Response, settings: Settings, tokens: auth.IssuedTokens
) -> TokenResponse:
    remaining = tokens.session_expires_at - datetime.now(UTC)
    response.set_cookie(
        REFRESH_COOKIE,
        tokens.refresh_token,
        max_age=int(remaining.total_seconds()),
        **cookie_options(settings),
    )
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(
        access_token=tokens.access_token,
        expires_in=settings.access_token_minutes * 60,
    )


def invalid_session() -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, "The session is invalid or has expired."
    )


def client_address(request: Request) -> str:
    """Return the caller's address, or its network for IPv6.

    Behind a reverse proxy this is the proxy, unless FORWARDED_ALLOW_IPS tells
    Uvicorn to trust it. Never read X-Forwarded-For here: callers can forge it.
    """
    host = request.client.host if request.client else "unknown"
    try:
        address = ip_address(host)
    except ValueError:
        return host
    if isinstance(address, IPv6Address):
        # One customer usually gets a whole /64, so single addresses mean little.
        return str(ip_network((address, 64), strict=False))
    return host
