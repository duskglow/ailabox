"""Health, version and first-run setup."""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from neutron import __version__
from neutron.api.v1.auth import Throttle
from neutron.api.v1.schemas import UserOut
from neutron.auth.crypto import validate_password_strength
from neutron.auth.sessions import DB, AppSettings, client_ip, create_session
from neutron.setup_state import check_setup_token, create_admin, needs_setup

router = APIRouter(tags=["system"])

USERNAME_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,200}$")


class Health(BaseModel):
    status: str
    version: str
    database: str


class SetupStatus(BaseModel):
    needs_setup: bool
    version: str


class SetupAdminIn(BaseModel):
    setup_token: str = Field(min_length=1, max_length=200)
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=1024)


@router.get("/health", response_model=Health)
async def health(db: DB, response: Response) -> Health:
    """Liveness and database connectivity. Doesn't require a login."""
    try:
        await db.execute(text("SELECT 1"))
        database = "ok"
    except Exception:
        database = "unavailable"
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return Health(
        status="ok" if database == "ok" else "degraded", version=__version__, database=database
    )


@router.get("/setup", response_model=SetupStatus)
async def setup_status(db: DB) -> SetupStatus:
    return SetupStatus(needs_setup=await needs_setup(db), version=__version__)


@router.post("/setup/admin", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def setup_admin(
    body: SetupAdminIn,
    request: Request,
    response: Response,
    db: DB,
    settings: AppSettings,
    throttle: Throttle,
) -> UserOut:
    """Create the first administrator. Requires the setup token from the API log."""
    if not await needs_setup(db):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Setup is already complete.")
    ip = client_ip(request)
    if wait := throttle.retry_after("__setup__", ip):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again later.",
            headers={"Retry-After": str(wait)},
        )
    if not await check_setup_token(db, settings, body.setup_token.strip()):
        throttle.failure("__setup__", ip)
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Setup token is incorrect.")
    if not USERNAME_RE.match(body.username):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="User name may contain letters, digits and . _ @ + - only.",
        )
    if problem := validate_password_strength(body.password):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=problem)
    user = await create_admin(db, body.username, body.password)
    await create_session(db, user, request, response, settings)
    await db.commit()
    return UserOut.from_user(user)
