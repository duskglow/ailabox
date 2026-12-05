"""People: administrators add and manage the people on this server.

Each person has their own account and mailbox. An administrator gives them a temporary
password to hand over in person (Ailabox sends no mail on its own); they choose their own
at their first sign-in. The last administrator can't be removed, demoted or disabled,
and nobody can do any of that to themselves.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from ailabox import policy, stalwart
from ailabox.api.v1.mail import Jmap, link_found
from ailabox.api.v1.onboarding import create_and_link
from ailabox.api.v1.policies import PolicyOut
from ailabox.api.v1.system import USERNAME_RE
from ailabox.auth.crypto import hash_password, validate_password_strength
from ailabox.auth.sessions import DB, AdminPrincipal, AppSettings
from ailabox.db.models import Account, ApiToken, Session, User, utcnow
from ailabox.jmap.client import JmapError
from ailabox.setup_state import create_user

router = APIRouter(prefix="/admin/users", tags=["people"])


class PersonOut(BaseModel):
    id: uuid.UUID
    account_id: uuid.UUID
    name: str
    username: str
    email_address: str | None
    is_admin: bool
    totp_enabled: bool
    disabled: bool
    must_change_password: bool = Field(description="Still has a temporary password.")
    last_active: datetime | None = Field(description="Last request from any of their sessions.")
    created_at: datetime


class NewMailbox(BaseModel):
    kind: Literal["new"] = "new"
    address: str = Field(min_length=3, max_length=320)
    mail_password: str = Field(
        min_length=8,
        max_length=256,
        description="The password their mail apps (phones, Thunderbird) sign in with.",
    )


class ExistingMailbox(BaseModel):
    kind: Literal["existing"] = "existing"
    address: str = Field(min_length=3, max_length=320)


class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(
        min_length=1,
        max_length=1024,
        description="A temporary password: they choose their own at their first sign-in.",
    )
    is_admin: bool = False
    mailbox: NewMailbox | ExistingMailbox | None = Field(
        None,
        discriminator="kind",
        description="A new mailbox, one already on the server, or none yet.",
    )


class PersonPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    is_admin: bool | None = None


class PasswordIn(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


class MailPasswordIn(BaseModel):
    password: str = Field(min_length=8, max_length=256)


class ExceptionOut(PolicyOut):
    exception: dict[str, Any] | None = Field(
        description="This person's exception; None: the same as everyone (policy)."
    )


class ExceptionIn(BaseModel):
    exception: dict[str, Any] | None


def _out(user: User, account: Account, last_active: datetime | None) -> PersonOut:
    return PersonOut(
        id=user.id, account_id=account.id, name=account.name, username=user.username,
        email_address=account.email_address, is_admin=user.is_admin,
        totp_enabled=user.totp_enabled, disabled=user.disabled_at is not None,
        must_change_password=user.must_change_password, last_active=last_active,
        created_at=user.created_at,
    )  # fmt: skip


async def _person(db: DB, user_id: uuid.UUID) -> tuple[User, Account]:
    user = await db.get(User, user_id)
    account = await db.get(Account, user.account_id) if user else None
    if user is None or account is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such person.")
    return user, account


async def _last_active(db: DB, user_id: uuid.UUID) -> datetime | None:
    stamp: datetime | None = await db.scalar(
        select(func.max(Session.last_seen_at)).where(Session.user_id == user_id)
    )
    return stamp


async def _not_last_admin(db: DB, user: User) -> None:
    """Refuse taking away the last working administrator."""
    others = await db.scalar(
        select(func.count()).where(
            User.is_admin.is_(True), User.disabled_at.is_(None), User.id != user.id
        )
    )
    if user.is_admin and user.disabled_at is None and not others:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="This is the last administrator: make someone else one first.",
        )


def _not_yourself(principal: AdminPrincipal, user: User, what: str) -> None:
    if principal.user.id == user.id:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"You can't {what} yourself.")


def _check_password(password: str) -> None:
    if problem := validate_password_strength(password):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=problem)


async def _sign_out(db: DB, user_id: uuid.UUID) -> None:
    await db.execute(delete(Session).where(Session.user_id == user_id))


@router.get("", response_model=list[PersonOut])
async def list_people(principal: AdminPrincipal, db: DB) -> list[PersonOut]:
    """Everyone with an account on this server."""
    rows = await db.execute(
        select(User, Account, func.max(Session.last_seen_at))
        .join(Account, Account.id == User.account_id)
        .outerjoin(Session, Session.user_id == User.id)
        .group_by(User.id, Account.id)
        .order_by(func.lower(Account.name), func.lower(User.username))
    )
    return [_out(u, a, last) for u, a, last in rows]


@router.post("", response_model=PersonOut, status_code=status.HTTP_201_CREATED)
async def add_person(
    body: PersonIn, principal: AdminPrincipal, db: DB, jmap: Jmap, settings: AppSettings
) -> PersonOut:
    """Add a person with a temporary password, and a new or existing mailbox."""
    username = body.username.strip()
    if not USERNAME_RE.match(username):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A sign-in name may contain letters, digits and . _ @ + - only.",
        )
    if await db.scalar(select(User.id).where(func.lower(User.username) == username.lower())):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{username} is already taken.")
    _check_password(body.password)
    found = None
    if isinstance(body.mailbox, ExistingMailbox):
        try:
            found = await stalwart.find_account(jmap, body.mailbox.address)
        except JmapError as e:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Stalwart error: {e}") from e
        if found is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, detail="No mailbox on this server has that address."
            )
    user = await create_user(
        db, username, body.password, is_admin=body.is_admin,
        account_name=body.name.strip(), must_change_password=True,
    )  # fmt: skip
    account_id = user.account_id
    await db.commit()
    try:
        if isinstance(body.mailbox, NewMailbox):
            await create_and_link(
                db, jmap, settings, account_id, body.mailbox.address, body.mailbox.mail_password
            )
        elif found is not None:
            await link_found(db, jmap, account_id, found)
    except HTTPException:
        # No mailbox: no person either, so the form can simply be sent again.
        await db.rollback()
        await db.execute(delete(Account).where(Account.id == account_id))
        await db.commit()
        raise
    user, account = await _person(db, user.id)
    await db.refresh(account)
    return _out(user, account, None)


@router.get("/{user_id}", response_model=PersonOut)
async def get_person(user_id: uuid.UUID, principal: AdminPrincipal, db: DB) -> PersonOut:
    user, account = await _person(db, user_id)
    return _out(user, account, await _last_active(db, user.id))


@router.patch("/{user_id}", response_model=PersonOut)
async def change_person(
    user_id: uuid.UUID, body: PersonPatch, principal: AdminPrincipal, db: DB
) -> PersonOut:
    """Rename someone, or make or stop them being an administrator."""
    user, account = await _person(db, user_id)
    if body.name is not None:
        account.name = body.name.strip()
    if body.is_admin is not None and body.is_admin != user.is_admin:
        if not body.is_admin:
            _not_yourself(principal, user, "stop being an administrator by")
            await _not_last_admin(db, user)
        user.is_admin = body.is_admin
    await db.commit()
    return _out(user, account, await _last_active(db, user.id))


@router.post("/{user_id}/password", response_model=PersonOut)
async def reset_password(
    user_id: uuid.UUID, body: PasswordIn, principal: AdminPrincipal, db: DB
) -> PersonOut:
    """A new temporary password: signs them out everywhere; they choose their own next."""
    user, account = await _person(db, user_id)
    _not_yourself(principal, user, "reset the password of")
    _check_password(body.password)
    user.password_hash = hash_password(body.password)
    user.must_change_password = True
    await _sign_out(db, user.id)
    await db.commit()
    return _out(user, account, None)


@router.post("/{user_id}/two-factor/reset", response_model=PersonOut)
async def reset_two_factor(user_id: uuid.UUID, principal: AdminPrincipal, db: DB) -> PersonOut:
    """Turn their two-step sign-in off (a lost phone). If it's required, they set it up again."""
    user, account = await _person(db, user_id)
    user.totp_enabled = False
    user.totp_secret = None
    user.totp_last_counter = None
    await db.commit()
    return _out(user, account, await _last_active(db, user.id))


@router.post("/{user_id}/mail-password", status_code=status.HTTP_204_NO_CONTENT)
async def set_mail_password(
    user_id: uuid.UUID, body: MailPasswordIn, principal: AdminPrincipal, db: DB, jmap: Jmap
) -> Response:
    """Change the password their mail apps sign in with (IMAP, SMTP)."""
    _, account = await _person(db, user_id)
    if not account.jmap_account_id:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="They have no mailbox yet.")
    try:
        await stalwart.set_account_password(jmap, account.jmap_account_id, body.password)
    except JmapError as e:
        if e.type == "invalidProperties":
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=e.description or "The mail server didn't accept that password.",
            ) from e
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Stalwart error: {e}") from e
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{user_id}/disable", response_model=PersonOut)
async def disable_person(user_id: uuid.UUID, principal: AdminPrincipal, db: DB) -> PersonOut:
    """They can't sign in, and their sessions and tokens stop working. Mail still arrives."""
    user, account = await _person(db, user_id)
    _not_yourself(principal, user, "disable")
    await _not_last_admin(db, user)
    if user.disabled_at is None:
        user.disabled_at = utcnow()
    await _sign_out(db, user.id)
    await db.commit()
    return _out(user, account, None)


@router.post("/{user_id}/enable", response_model=PersonOut)
async def enable_person(user_id: uuid.UUID, principal: AdminPrincipal, db: DB) -> PersonOut:
    user, account = await _person(db, user_id)
    user.disabled_at = None
    await db.commit()
    return _out(user, account, await _last_active(db, user.id))


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_person(
    user_id: uuid.UUID,
    principal: AdminPrincipal,
    db: DB,
    jmap: Jmap,
    mailbox: Literal["keep", "delete"] = Query(
        description="keep: the mail stays on the mail server and can be linked again. "
        "delete: the mailbox and all its mail are deleted, with no undo."
    ),
    confirm: str = Query(description="Their sign-in name, typed again."),
) -> Response:
    """Remove a person from Ailabox: their settings, index, sessions and tokens."""
    user, account = await _person(db, user_id)
    _not_yourself(principal, user, "remove")
    await _not_last_admin(db, user)
    if confirm.strip().lower() != user.username.lower():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Type their sign-in name to confirm."
        )
    others = await db.scalar(
        select(func.count()).where(User.account_id == account.id, User.id != user.id)
    )
    jmap_id = account.jmap_account_id
    await db.execute(delete(ApiToken).where(ApiToken.user_id == user.id))
    if others:
        await db.execute(delete(User).where(User.id == user.id))  # shared: only them
        jmap_id = None
    else:
        await policy.forget_account(db, account.id)
        # In the database, so its ON DELETE CASCADE takes everything of theirs with it.
        await db.execute(delete(Account).where(Account.id == account.id))
    await db.commit()
    if mailbox == "delete" and jmap_id:
        try:
            await stalwart.delete_account(jmap, jmap_id)
        except JmapError as e:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                detail=f"They're removed from Ailabox, but the mail server didn't delete the "
                f"mailbox ({e}). It's still there, unlinked.",
            ) from e
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- exceptions to policies -------------------------------------------------------------


async def _exceptions(db: DB, account_id: uuid.UUID, settings: AppSettings) -> list[ExceptionOut]:
    everyone = await policy.policies(db)
    mine = await policy.exceptions(db, account_id)
    return [
        ExceptionOut(
            key=d.key,
            kind=d.kind,
            type=d.type,
            group=d.group,
            label=d.label,
            help=d.help,
            built_in=d.code_default(settings),
            policy=everyone.get(d.key),
            exception=mine.get(d.key),
        )
        for d in policy.DEFINITIONS
    ]


@router.get("/{user_id}/policies", response_model=list[ExceptionOut])
async def person_policies(
    user_id: uuid.UUID, principal: AdminPrincipal, db: DB, settings: AppSettings
) -> list[ExceptionOut]:
    """Everyone's policies, and this person's exceptions to them."""
    _, account = await _person(db, user_id)
    return await _exceptions(db, account.id, settings)


@router.put("/{user_id}/policies/{key}", response_model=list[ExceptionOut])
async def set_person_policy(
    user_id: uuid.UUID,
    key: str,
    body: ExceptionIn,
    principal: AdminPrincipal,
    db: DB,
    settings: AppSettings,
) -> list[ExceptionOut]:
    """Make an exception for this person (null: the same as everyone)."""
    _, account = await _person(db, user_id)
    if key not in policy.BY_KEY:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such setting.")
    try:
        await policy.set_exception(db, account.id, key, body.exception, principal.user.id)
    except policy.PolicyError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    return await _exceptions(db, account.id, settings)
