"""Snooze, scheduled sends and sending preferences."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from ailabox.api.v1.mail import (
    Address,
    Jmap,
    Linked,
    WritePrincipal,
    linked_account,
    thread_ids_of,
)
from ailabox.auth.sessions import DB
from ailabox.db import engine as db_engine
from ailabox.db.models import Account, Message, ScheduledSend, utcnow
from ailabox.jmap.client import JmapError
from ailabox.mail import later
from ailabox.mail.service import MailError

router = APIRouter(tags=["later"])

UndoSeconds = Literal[0, 5, 10, 20, 30]
FirstView = Literal["mail", "today", "days"]
DEFAULT_UNDO: UndoSeconds = 10


class SnoozeIn(BaseModel):
    thread_ids: list[str] = Field(min_length=1, max_length=1000)
    until: datetime = Field(description="When the conversations come back to the inbox.")


class UnsnoozeIn(BaseModel):
    thread_ids: list[str] = Field(min_length=1, max_length=1000)


class LaterOut(BaseModel):
    updated: int


class ScheduledOut(BaseModel):
    submission_id: str
    message_id: uuid.UUID | None
    thread_id: str
    subject: str
    to: list[Address]
    send_at: datetime


class Preferences(BaseModel):
    undo_seconds: UndoSeconds = Field(
        default=DEFAULT_UNDO,
        description="How long a sent message is held so it can be undone (0: send at once).",
    )
    conversations: bool = Field(
        default=True,
        description="Group messages into conversations in the mail list. Off: one row per "
        "message (its id is 'm:<message id>').",
    )
    first_view: FirstView = Field(
        default="mail",
        description="What the app opens on: the mail list, Today, or Days (Day View's cards).",
    )


class PreferencesPatch(BaseModel):
    undo_seconds: UndoSeconds | None = None
    conversations: bool | None = None
    first_view: FirstView | None = None


def _errors(e: Exception) -> HTTPException:
    if isinstance(e, MailError):
        return HTTPException(e.status, detail=str(e))
    return HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Stalwart error: {e}")


@router.post("/snooze", response_model=LaterOut)
async def snooze(body: SnoozeIn, principal: WritePrincipal, db: DB, jmap: Jmap) -> LaterOut:
    """Move conversations to Snoozed until a time, when they return to the inbox, unread.

    A reply in the conversation brings it back sooner.
    """
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    until = body.until if body.until.tzinfo else body.until.replace(tzinfo=UTC)
    now = utcnow()
    if until <= now:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Pick a later time.")
    if until > now + later.MAX_SNOOZE:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Snooze for a year at most."
        )
    try:
        n = await later.snooze(
            db,
            db_engine.session_factory(),
            jmap,
            account.id,
            account.jmap_account_id,
            await thread_ids_of(db, account.id, body.thread_ids),
            until,
        )
    except (MailError, JmapError) as e:
        raise _errors(e) from e
    return LaterOut(updated=n)


@router.post("/snooze/cancel", response_model=LaterOut)
async def unsnooze(body: UnsnoozeIn, principal: WritePrincipal, db: DB, jmap: Jmap) -> LaterOut:
    """Bring snoozed conversations back to the inbox now."""
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    try:
        n = await later.unsnooze(
            db,
            db_engine.session_factory(),
            jmap,
            account.id,
            account.jmap_account_id,
            await thread_ids_of(db, account.id, body.thread_ids),
        )
    except (MailError, JmapError) as e:
        raise _errors(e) from e
    return LaterOut(updated=n)


@router.get("/scheduled", response_model=list[ScheduledOut])
async def list_scheduled(account: Linked, db: DB) -> list[ScheduledOut]:
    """Messages waiting to be sent later, soonest first."""
    rows = (
        await db.execute(
            select(ScheduledSend, Message)
            .outerjoin(
                Message,
                (Message.account_id == ScheduledSend.account_id)
                & (Message.jmap_id == ScheduledSend.email_jmap_id),
            )
            .where(ScheduledSend.account_id == account.id)
            .order_by(ScheduledSend.send_at)
        )
    ).all()
    return [
        ScheduledOut(
            submission_id=s.submission_id,
            message_id=m.id if m else None,
            thread_id=s.thread_jmap_id,
            subject=m.subject if m else "",
            to=[Address(name=a.get("name") or "", email=a.get("email") or "") for a in m.to]
            if m
            else [],
            send_at=s.send_at,
        )
        for s, m in rows
    ]


def _prefs(account: Account) -> Preferences:
    return Preferences.model_validate(
        {k: v for k, v in (account.preferences or {}).items() if k in Preferences.model_fields}
    )


@router.get("/preferences", response_model=Preferences)
async def get_preferences(account: Linked) -> Preferences:
    return _prefs(account)


@router.patch("/preferences", response_model=Preferences)
async def update_preferences(
    body: PreferencesPatch, principal: WritePrincipal, db: DB
) -> Preferences:
    account = await db.get(Account, principal.account_id)
    if account is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No account.")
    prefs = dict(account.preferences or {})
    prefs.update(body.model_dump(exclude_none=True))
    account.preferences = prefs
    await db.commit()
    return _prefs(account)
