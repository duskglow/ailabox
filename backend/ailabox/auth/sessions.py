"""Login sessions, API-token authentication and the request principal."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox import policy
from ailabox.auth.crypto import TOKEN_PREFIX, hash_token, new_token, tokens_equal
from ailabox.config import Settings, get_settings
from ailabox.db.engine import get_db
from ailabox.db.models import ApiToken, Session, User, utcnow

SESSION_COOKIE = "ailabox_session"
CSRF_COOKIE = "ailabox_csrf"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_TOUCH_INTERVAL = timedelta(minutes=5)


@dataclass
class Principal:
    user: User
    account_id: uuid.UUID
    via: Literal["session", "token"]
    session_id: str | None = None
    scopes: tuple[str, ...] = ("*",)


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


async def create_session(
    db: AsyncSession, user: User, request: Request, response: Response, settings: Settings
) -> Session:
    token = new_token()
    csrf = new_token(24)
    now = utcnow()
    session = Session(
        id=hash_token(token),
        user_id=user.id,
        account_id=user.account_id,
        csrf_token=csrf,
        created_at=now,
        last_seen_at=now,
        expires_at=now + timedelta(hours=settings.security.session_ttl_hours),
        user_agent=(request.headers.get("user-agent") or "")[:400] or None,
        ip_address=client_ip(request),
    )
    db.add(session)
    max_age = settings.security.session_ttl_hours * 3600
    secure = settings.server.secure_cookies
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/",
    )
    # Readable by the SPA so it can echo it in the CSRF header.
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        max_age=max_age,
        httponly=False,
        secure=secure,
        samesite="strict",
        path="/",
    )
    return session


def clear_session_cookies(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


async def delete_expired_sessions(db: AsyncSession) -> None:
    await db.execute(delete(Session).where(Session.expires_at < utcnow()))


_UNAUTHENTICATED = HTTPException(
    status.HTTP_401_UNAUTHORIZED,
    detail="Not signed in.",
    headers={"WWW-Authenticate": "Bearer"},
)


async def _from_bearer(db: AsyncSession, token: str) -> Principal:
    if not token.startswith(TOKEN_PREFIX):
        raise _UNAUTHENTICATED
    row = (
        await db.execute(
            select(ApiToken, User)
            .join(User, User.id == ApiToken.user_id)
            .where(ApiToken.token_hash == hash_token(token))
        )
    ).first()
    if row is None:
        raise _UNAUTHENTICATED
    api_token, user = row
    now = utcnow()
    if api_token.expires_at is not None and api_token.expires_at < now:
        raise _UNAUTHENTICATED
    if api_token.last_used_at is None or now - api_token.last_used_at > _TOUCH_INTERVAL:
        api_token.last_used_at = now
        await db.commit()
    return Principal(
        user=user, account_id=api_token.account_id, via="token", scopes=tuple(api_token.scopes)
    )


async def _from_cookie(db: AsyncSession, request: Request, token: str) -> Principal:
    row = (
        await db.execute(
            select(Session, User)
            .join(User, User.id == Session.user_id)
            .where(Session.id == hash_token(token))
        )
    ).first()
    if row is None:
        raise _UNAUTHENTICATED
    session, user = row
    now = utcnow()
    if session.expires_at < now:
        await db.delete(session)
        await db.commit()
        raise _UNAUTHENTICATED
    if request.method not in SAFE_METHODS:
        sent = request.headers.get(CSRF_HEADER, "")
        if not sent or not tokens_equal(sent, session.csrf_token):
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="CSRF token missing or invalid.")
    if now - session.last_seen_at > _TOUCH_INTERVAL:
        session.last_seen_at = now
        await db.commit()
    return Principal(user=user, account_id=session.account_id, via="session", session_id=session.id)


# While two-step sign-in is required and not set up, a signed-in user can only do this.
TWO_FACTOR_SETUP_PATHS = frozenset({
    "/api/v1/auth/me", "/api/v1/auth/totp/setup", "/api/v1/auth/totp/enable",
    "/api/v1/auth/logout",
})  # fmt: skip
TWO_FACTOR_REQUIRED = "two_factor_required"
# While someone has a temporary password from an administrator, they can only do this.
PASSWORD_CHANGE_PATHS = frozenset(
    {"/api/v1/auth/me", "/api/v1/auth/password", "/api/v1/auth/logout"}
)
PASSWORD_CHANGE_REQUIRED = "password_change_required"  # noqa: S105 - a reason, not a password


async def _check_policies(db: AsyncSession, request: Request, principal: Principal) -> None:
    """What administrators decided: disabled people, temporary passwords, tokens and
    two-step sign-in (ailabox/policy.py)."""
    user = principal.user
    if user.disabled_at is not None:
        raise _UNAUTHENTICATED
    if user.must_change_password and (
        principal.via == "token" or request.url.path not in PASSWORD_CHANGE_PATHS
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=PASSWORD_CHANGE_REQUIRED)
    if principal.via == "token" and not await policy.allowed(
        db, "security.api_tokens", is_admin=user.is_admin, account_id=principal.account_id
    ):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Your administrator has turned off API tokens."
        )
    if user.totp_enabled or not await policy.required_2fa(db, principal.account_id):
        return
    if principal.via == "token" or request.url.path not in TWO_FACTOR_SETUP_PATHS:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=TWO_FACTOR_REQUIRED)


async def must_set_up_2fa(db: AsyncSession, user: User) -> bool:
    return not user.totp_enabled and await policy.required_2fa(db, user.account_id)


async def current_principal(
    request: Request, db: Annotated[AsyncSession, Depends(get_db)]
) -> Principal:
    auth = request.headers.get("authorization", "")
    cookie = request.cookies.get(SESSION_COOKIE)
    if auth.lower().startswith("bearer "):
        principal = await _from_bearer(db, auth[7:].strip())
    elif cookie:
        principal = await _from_cookie(db, request, cookie)
    else:
        raise _UNAUTHENTICATED
    await _check_policies(db, request, principal)
    return principal


def require_scope(scope: str):  # type: ignore[no-untyped-def]
    """Dependency factory: the principal must hold ``scope`` (sessions hold all scopes)."""

    async def _check(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
        if "*" not in principal.scopes and scope not in principal.scopes:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail=f"Token lacks scope '{scope}'.")
        return principal

    return _check


async def require_admin(
    principal: Annotated[Principal, Depends(require_scope("admin"))],
) -> Principal:
    """An administrator, signed in or with a token holding the admin scope."""
    if not principal.user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Administrators only.")
    return principal


async def require_session(
    principal: Annotated[Principal, Depends(current_principal)],
) -> Principal:
    """Account-security actions are only allowed from an interactive login, not a token."""
    if principal.via != "session":
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="This action requires a login session."
        )
    return principal


CurrentPrincipal = Annotated[Principal, Depends(current_principal)]
SessionPrincipal = Annotated[Principal, Depends(require_session)]
AdminPrincipal = Annotated[Principal, Depends(require_admin)]
DB = Annotated[AsyncSession, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_settings)]
