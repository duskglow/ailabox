"""Senders: mail grouped by who sent it, and deciding what happens to each sender's mail.

See ailabox/senders.py. Deciding files the sender's existing mail a thousand messages per
request; the client asks again until ``remaining`` is 0, which also makes an interrupted
run safe to repeat. The decision then applies to new mail too.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from ailabox import senders
from ailabox.api.v1.mail import Jmap, Linked, WritePrincipal, linked_account
from ailabox.auth.sessions import DB, AppSettings
from ailabox.db import engine as db_engine
from ailabox.jmap.client import JmapError
from ailabox.mail.service import MailError

router = APIRouter(prefix="/senders", tags=["senders"])

MAX_CATEGORIZE = 500


class SenderOut(BaseModel):
    key: str = Field(description="A domain, or an address for shared providers such as gmail.com.")
    name: str = Field(description="The display name on their latest message.")
    addresses: int = Field(description="Different addresses this sender's mail came from.")
    count: int
    unread: int
    in_inbox: int
    last: datetime
    on_list: bool = Field(description="Some of it came through a mailing list.")
    replied: bool = Field(description="You've written to them (or their domain).")
    decision: Literal["keep", "low", "spam"] | None
    category: str | None = Field(description="The language model's category, if asked for.")
    category_reason: str | None
    category_pending: bool
    unsubscribe_message_id: uuid.UUID | None = Field(
        description="Their latest list mail, for one-click unsubscribe."
    )


class SendersOut(BaseModel):
    total: int = Field(description="Senders matching the filter.")
    messages: int = Field(description="Their messages.")
    llm: bool = Field(description="Categories can be asked for.")
    senders: list[SenderOut]


class DecideIn(BaseModel):
    key: str = Field(min_length=1, max_length=320)
    decision: Literal["keep", "low", "spam"] | None = Field(
        description="Null clears the decision. Mail already filed stays where it is."
    )


class DecideOut(BaseModel):
    changed: int
    remaining: int = Field(description="Still to file: ask again until this is 0.")


class CategorizeIn(BaseModel):
    keys: list[str] = Field(min_length=1, max_length=MAX_CATEGORIZE)


class CategorizeOut(BaseModel):
    queued: int


def _llm_allowed(settings: AppSettings) -> bool:
    return settings.ai.llm_provider != "none" and settings.ai.llm_classification


@router.get("", response_model=SendersOut)
async def list_senders(
    account: Linked,
    db: DB,
    settings: AppSettings,
    by: Literal["domain", "address"] = "domain",
    show: senders.Show = "undecided",
    q: Annotated[str, Query(max_length=320)] = "",
    sort: senders.Sort = "count",
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SendersOut:
    """Everyone who sends you mail, biggest first, with what you've decided about them."""
    total, messages, rows = await senders.list_senders(
        db,
        account.id,
        by_address=by == "address",
        show=show,
        q=q,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return SendersOut(
        total=total,
        messages=messages,
        llm=_llm_allowed(settings),
        senders=[
            SenderOut(
                key=r.key,
                name=r.name,
                addresses=r.addresses,
                count=r.count,
                unread=r.unread,
                in_inbox=r.in_inbox,
                last=r.last,
                on_list=r.on_list,
                replied=r.replied,
                decision=r.decision,
                category=r.category,
                category_reason=r.category_reason,
                category_pending=r.category_pending,
                unsubscribe_message_id=r.unsubscribe_message_id,
            )
            for r in rows
        ],
    )


@router.post("/decide", response_model=DecideOut)
async def decide(body: DecideIn, principal: WritePrincipal, db: DB, jmap: Jmap) -> DecideOut:
    """Record a decision and file up to a thousand of the sender's messages.

    Low priority: labelled "Low priority" and out of the inbox. Spam: into the spam
    folder. Keep: nothing moves. Repeat until ``remaining`` is 0.
    """
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    key = body.key.strip().lower()
    await senders.set_decision(db, account.id, key, body.decision)
    if body.decision is None:
        return DecideOut(changed=0, remaining=0)
    try:
        changed, remaining = await senders.file_batch(
            db, db_engine.session_factory(), jmap, account.id, account.jmap_account_id, key,
            body.decision,
        )  # fmt: skip
    except MailError as e:
        raise HTTPException(e.status, detail=str(e)) from e
    except JmapError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Mail server error: {e}") from e
    return DecideOut(changed=changed, remaining=remaining)


@router.post("/categorize", response_model=CategorizeOut)
async def categorize(
    body: CategorizeIn, principal: WritePrincipal, db: DB, settings: AppSettings
) -> CategorizeOut:
    """Ask the language model to categorize these senders, from their recent subjects.

    Runs in the background, a few senders at a time; the list shows results as they come.
    """
    account = await linked_account(principal, db)
    if not _llm_allowed(settings):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="The language model isn't set up for reading mail (ai.llm_classification).",
        )
    keys = sorted({k.strip().lower() for k in body.keys if k.strip()})
    return CategorizeOut(queued=await senders.request_categories(db, account.id, keys))
