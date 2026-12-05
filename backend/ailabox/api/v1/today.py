"""Today: the day's mail as a briefing (see ailabox/brief.py)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from ailabox import brief, policy
from ailabox.ai.classify import NEEDS_ACTION, NEEDS_REPLY
from ailabox.api.v1.mail import Jmap, Linked, WritePrincipal, _own_message, linked_account
from ailabox.auth.sessions import DB, AppSettings
from ailabox.db import engine as db_engine
from ailabox.jmap.client import JmapError
from ailabox.mail.service import MailError, apply_action

router = APIRouter(prefix="/today", tags=["today"])


class TodayItem(BaseModel):
    id: uuid.UUID
    thread_id: str
    subject: str
    from_name: str
    from_email: str
    received_at: datetime
    digest: str | None = Field(description="The language model's one-line note, if written.")
    note: str | None = Field(description="Why it needs you, if the model said.")
    tags: list[str] = Field(description="needs-reply and/or needs-action.")
    flagged: bool
    seen: bool
    risk_level: Literal["ok", "suspicious", "scam"]
    risk_reasons: list[str]
    carried: bool = Field(description="From an earlier day, still open.")
    new: bool = Field(description="Arrived since you last opened Today.")


class TodayRef(BaseModel):
    id: uuid.UUID
    thread_id: str


class TodaySentence(BaseModel):
    text: str
    refs: list[TodayRef]


class TodayParagraph(BaseModel):
    sentences: list[TodaySentence]


class TodaySubscription(BaseModel):
    key: str = Field(description="Sender key, as in Senders (a domain or an address).")
    name: str
    count: int
    unread: int
    latest_subject: str
    latest_id: uuid.UUID
    latest_thread_id: str
    decision: str | None


class TodayOut(BaseModel):
    day: date
    disclaimer: str
    summary_status: Literal["ready", "writing", "waiting", "off", "no_model"] = Field(
        description="ready: written; writing: being written; waiting: the model is "
        "unavailable; off: turned off in Administration → AI; no_model: needs a language model "
        "allowed to read mail."
    )
    summary: list[TodayParagraph]
    summary_written_at: datetime | None
    summary_omitted: int = Field(description="Today's messages the summary had no room for.")
    needs_you: list[TodayItem]
    needs_you_older: int = Field(description="Open items older than the briefing looks back.")
    mail: list[TodayItem] = Field(description="Today's other mail, which the summary covers.")
    subscriptions: list[TodaySubscription]
    junk: int
    scams_hidden: int
    scams: list[TodayItem] = Field(description="Likely scams, when they aren't hidden.")
    earlier_unseen: int = Field(description="Unread inbox mail from before today.")
    total: int = Field(description="Messages that arrived today.")


class SeenIn(BaseModel):
    tz: str = Field("UTC", max_length=64)


class DoneIn(BaseModel):
    message_id: uuid.UUID


def _embed_model(settings: AppSettings) -> str | None:
    ai = settings.ai
    return ai.embedding_model if ai.embedding_provider != "none" else None


@router.get("", response_model=TodayOut)
async def today(
    account: Linked,
    db: DB,
    settings: AppSettings,
    tz: str = Query("UTC", max_length=64, description="The browser's time zone."),
) -> TodayOut:
    row = await brief.touch(db, account.id, tz)
    s = await brief.sections(db, settings, account.id, row.tz, _embed_model(settings))
    await db.commit()
    since = row.seen_at
    ai = settings.ai
    prefs = await policy.preferences(db, account.id, settings)
    content: dict[str, Any] = row.content or {}
    summary_status: str
    if not prefs["ai.today_briefing"].value:
        summary_status = "off"
    elif row.content is not None:
        summary_status = "ready"
    elif ai.llm_provider == "none" or not prefs["ai.read_mail"].value:
        summary_status = "no_model"
    elif row.error:
        summary_status = "waiting"
    else:
        summary_status = "writing"

    def items(xs: list[brief.Item]) -> list[TodayItem]:
        return [TodayItem.model_validate(i.as_dict(since)) for i in xs]

    return TodayOut(
        day=s.day,
        disclaimer=brief.DISCLAIMER,
        summary_status=summary_status,
        summary=[TodayParagraph.model_validate(p) for p in content.get("paragraphs", [])],
        summary_written_at=row.generated_at,
        summary_omitted=int(content.get("omitted", 0)),
        needs_you=items(s.needs_you),
        needs_you_older=s.needs_you_older,
        mail=items(s.mail),
        subscriptions=[TodaySubscription.model_validate(g) for g in s.subscriptions],
        junk=s.junk,
        scams_hidden=s.scams if prefs["ai.today_hide_scams"].value else 0,
        scams=items(s.scams_shown),
        earlier_unseen=s.earlier_unseen,
        total=s.total_today,
    )


@router.post("/seen", status_code=status.HTTP_204_NO_CONTENT)
async def seen(body: SeenIn, principal: WritePrincipal, db: DB) -> None:
    """You've looked at Today: what arrives after this is marked new next time."""
    account = await linked_account(principal, db)
    await brief.mark_seen(db, account.id, body.tz)
    await db.commit()


@router.post("/done", status_code=status.HTTP_204_NO_CONTENT)
async def done(body: DoneIn, principal: WritePrincipal, db: DB, jmap: Jmap) -> None:
    """Take a message off Needs you: clears its needs-reply/needs-action tags and its star."""
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    m = await _own_message(db, account, body.message_id)
    m.ai_tags = [t for t in m.ai_tags if t not in (NEEDS_REPLY, NEEDS_ACTION)]
    await db.commit()
    if m.is_flagged:
        try:
            await apply_action(
                db, db_engine.session_factory(), jmap, account.id, account.jmap_account_id,
                [m], "unflag",
            )  # fmt: skip
        except MailError as e:
            raise HTTPException(e.status, detail=str(e)) from e
        except JmapError as e:
            detail = f"Mail server error: {e}"
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=detail) from e
