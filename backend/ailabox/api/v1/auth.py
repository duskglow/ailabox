"""Login, logout, the current user, password change and TOTP two-factor setup."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from ailabox import policy
from ailabox.api.v1.schemas import UserOut
from ailabox.auth.crypto import (
    hash_password,
    new_totp_secret,
    password_needs_rehash,
    totp_uri,
    validate_password_strength,
    verify_password,
    verify_totp,
)
from ailabox.auth.ratelimit import LoginThrottle
from ailabox.auth.sessions import (
    DB,
    AppSettings,
    CurrentPrincipal,
    SessionPrincipal,
    clear_session_cookies,
    client_ip,
    create_session,
    must_set_up_2fa,
)
from ailabox.db.models import Session, User

router = APIRouter(prefix="/auth", tags=["auth"])


def get_throttle(request: Request) -> LoginThrottle:
    throttle: LoginThrottle = request.app.state.login_throttle
    return throttle


Throttle = Annotated[LoginThrottle, Depends(get_throttle)]


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=1024)
    totp_code: str | None = Field(default=None, max_length=12)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(
        "",
        max_length=1024,
        description="Not needed while you have a temporary password from an administrator.",
    )
    new_password: str = Field(min_length=1, max_length=1024)


class TotpSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


class TotpCodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=12)


class TotpDisableIn(BaseModel):
    password: str = Field(min_length=1, max_length=1024)
    code: str = Field(min_length=6, max_length=12)


def _too_many(retry_after: int) -> HTTPException:
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many failed attempts. Try again later.",
        headers={"Retry-After": str(retry_after)},
    )


@router.post("/login", response_model=UserOut)
async def login(
    body: LoginIn,
    request: Request,
    response: Response,
    db: DB,
    settings: AppSettings,
    throttle: Throttle,
) -> UserOut:
    """Sign in with a password, plus a TOTP code if two-factor is on.

    If two-factor is on and no code was sent, responds 401 with ``detail`` set to
    ``totp_required``; send the request again with ``totp_code``.
    """
    ip = client_ip(request)
    if wait := throttle.retry_after(body.username, ip):
        raise _too_many(wait)

    user = await db.scalar(select(User).where(func.lower(User.username) == body.username.lower()))
    if (
        not verify_password(user.password_hash if user else None, body.password)
        or user is None
        or user.disabled_at is not None  # the same answer: no telling who's disabled
    ):
        throttle.failure(body.username, ip)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Incorrect user name or password.")

    if user.totp_enabled and user.totp_secret:
        if not body.totp_code:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="totp_required")
        counter = verify_totp(user.totp_secret, body.totp_code, user.totp_last_counter)
        if counter is None:
            throttle.failure(body.username, ip)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Incorrect two-factor code.")
        user.totp_last_counter = counter

    throttle.success(body.username, ip)
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
    await create_session(db, user, request, response, settings)
    await db.commit()
    return UserOut.from_user(user, await must_set_up_2fa(db, user))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(principal: SessionPrincipal, response: Response, db: DB) -> None:
    await db.execute(delete(Session).where(Session.id == principal.session_id))
    await db.commit()
    clear_session_cookies(response)


@router.get("/me", response_model=UserOut)
async def me(principal: CurrentPrincipal, db: DB) -> UserOut:
    return UserOut.from_user(principal.user, await must_set_up_2fa(db, principal.user))


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    body: PasswordChangeIn,
    principal: SessionPrincipal,
    db: DB,
    request: Request,
    throttle: Throttle,
) -> None:
    """Change the password. Signs out every other session."""
    user = principal.user
    ip = client_ip(request)
    if wait := throttle.retry_after(user.username, ip):
        raise _too_many(wait)
    if not user.must_change_password and not verify_password(
        user.password_hash, body.current_password
    ):
        throttle.failure(user.username, ip)
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Current password is incorrect.")
    if problem := validate_password_strength(body.new_password):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=problem)
    if user.must_change_password and verify_password(user.password_hash, body.new_password):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Choose a password of your own, not the temporary one.",
        )
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    await db.execute(
        delete(Session).where(Session.user_id == user.id, Session.id != principal.session_id)
    )
    await db.commit()


@router.post("/totp/setup", response_model=TotpSetupOut)
async def totp_setup(principal: SessionPrincipal, db: DB) -> TotpSetupOut:
    """Start two-factor setup: returns a new secret to add to an authenticator app.

    Two-factor isn't on until the code is confirmed with ``/auth/totp/enable``.
    """
    user = principal.user
    if user.totp_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Two-factor is already on.")
    user.totp_secret = new_totp_secret()
    user.totp_last_counter = None
    await db.commit()
    return TotpSetupOut(
        secret=user.totp_secret, otpauth_uri=totp_uri(user.totp_secret, user.username)
    )


@router.post("/totp/enable", response_model=UserOut)
async def totp_enable(body: TotpCodeIn, principal: SessionPrincipal, db: DB) -> UserOut:
    user = principal.user
    if user.totp_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Two-factor is already on.")
    if not user.totp_secret:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Start two-factor setup first.")
    counter = verify_totp(user.totp_secret, body.code, None)
    if counter is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Incorrect code.")
    user.totp_enabled = True
    user.totp_last_counter = counter
    await db.commit()
    return UserOut.from_user(user)


@router.post("/totp/disable", response_model=UserOut)
async def totp_disable(
    body: TotpDisableIn, principal: SessionPrincipal, db: DB, request: Request, throttle: Throttle
) -> UserOut:
    user = principal.user
    ip = client_ip(request)
    if wait := throttle.retry_after(user.username, ip):
        raise _too_many(wait)
    if not user.totp_enabled or not user.totp_secret:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Two-factor is not on.")
    if await policy.required_2fa(db, user.account_id):
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="Your administrator requires two-step sign-in."
        )
    counter = verify_totp(user.totp_secret, body.code, user.totp_last_counter)
    if not verify_password(user.password_hash, body.password) or counter is None:
        throttle.failure(user.username, ip)
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Password or code is incorrect.")
    user.totp_enabled = False
    user.totp_secret = None
    user.totp_last_counter = None
    await db.commit()
    return UserOut.from_user(user)
