"""Mailboxes, conversations, messages, attachments, actions and live events."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox import keys
from ailabox.auth.sessions import DB, AppSettings, Principal, require_scope
from ailabox.db import engine as db_engine
from ailabox.db.models import Account, Mailbox, Message, MessageRisk, ScheduledSend, Suggestion
from ailabox.jmap.client import JmapClient, JmapError
from ailabox.mail import later
from ailabox.mail import proxy as image_proxy
from ailabox.mail.service import (
    Action,
    MailError,
    apply_action,
    blob_url,
    fetch_body,
    link_check,
    message_blob_ids,
)
from ailabox.pgp import reading as pgp_reading
from ailabox.pgp.core import PgpError
from ailabox.pgp.store import load_keyring
from ailabox.risk import verdict as risk_verdict
from ailabox.search.engine import matching_messages
from ailabox.smime.core import SmimeError
from ailabox.smime.store import load_store, remember_signer
from ailabox.stalwart import StalwartAccount, find_account, shared_client
from ailabox.translate import service as translate_service

log = logging.getLogger(__name__)
router = APIRouter(tags=["mail"])

MAX_BULK = 10_000

ReadPrincipal = Annotated[Principal, Depends(require_scope("mail:read"))]
WritePrincipal = Annotated[Principal, Depends(require_scope("mail:write"))]

# Responses that carry message content are never cached and never run as pages.
CONTENT_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox"
    ),
}


def get_jmap(settings: AppSettings) -> JmapClient:
    return shared_client(settings)


Jmap = Annotated[JmapClient, Depends(get_jmap)]


async def linked_account(principal: ReadPrincipal, db: DB) -> Account:
    account = await db.get(Account, principal.account_id)
    if account is None or not account.jmap_account_id:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="No mailbox is linked yet.")
    return account


Linked = Annotated[Account, Depends(linked_account)]


def _mail_error(e: MailError) -> HTTPException:
    return HTTPException(e.status, detail=str(e))


# --- models ----------------------------------------------------------------------------


class Address(BaseModel):
    name: str
    email: str


class MailboxLink(BaseModel):
    linked: bool
    email_address: str | None
    message_count: int
    synced: bool


class LinkIn(BaseModel):
    address: str = Field(min_length=3, max_length=320)


class MailboxOut(BaseModel):
    id: uuid.UUID
    name: str
    role: str | None
    parent_id: uuid.UUID | None
    sort_order: int
    total: int
    unread: int


class ConversationOut(BaseModel):
    thread_id: str
    message_id: uuid.UUID
    subject: str
    preview: str
    senders: list[str]
    from_: list[Address] = Field(alias="from")
    to: list[Address] = Field(description="Recipients of the latest message.")
    received_at: datetime
    count: int
    unread: bool
    flagged: bool
    has_attachment: bool
    mailbox_ids: list[uuid.UUID]
    snoozed_until: datetime | None = Field(
        default=None, description="Set while the conversation is snoozed."
    )
    send_at: datetime | None = Field(
        default=None, description="When a message in it is scheduled to be sent."
    )

    model_config = {"populate_by_name": True}


class ConversationPage(BaseModel):
    items: list[ConversationOut]
    next_cursor: str | None


class MessageSummary(BaseModel):
    id: uuid.UUID
    thread_id: str
    subject: str
    preview: str
    from_: list[Address] = Field(alias="from")
    to: list[Address]
    cc: list[Address]
    reply_to: list[Address]
    sent_at: datetime | None
    received_at: datetime
    is_seen: bool
    is_flagged: bool
    is_draft: bool
    has_attachment: bool
    size: int
    mailbox_ids: list[uuid.UUID]

    model_config = {"populate_by_name": True}


class AttachmentOut(BaseModel):
    blob_id: str = Field(description="Reuse it to forward this attachment.")
    name: str
    type: str
    size: int
    url: str
    download_url: str
    inline: bool


class SuggestionBrief(BaseModel):
    id: uuid.UUID
    mailbox_id: uuid.UUID
    label: str
    confidence: float
    source: str
    reason: str


class ScheduledBrief(BaseModel):
    submission_id: str = Field(description="Cancel it with POST /send/{submission_id}/cancel.")
    send_at: datetime


class SignatureOut(BaseModel):
    status: Literal["verified", "unknown", "bad", "unchecked"] = Field(
        description="verified: a key you hold made it; unknown: you don't have the key; "
        "bad: the message changed after it was signed; unchecked: signed, but this kind of "
        "message (compressed, inside encryption) can't be checked yet."
    )
    fingerprint: str | None
    signer: str | None = Field(description="The signing key's first user ID.")
    matches_sender: bool = Field(description="The key belongs to the From address.")
    issuer: str | None = Field(default=None, description="S/MIME: the certificate's issuer.")


class SecurityOut(BaseModel):
    method: Literal["openpgp", "smime"]
    encrypted: bool
    signature: SignatureOut | None
    error: str | None = Field(description="Why it couldn't be decrypted or checked.")


class RiskOut(BaseModel):
    level: Literal["ok", "suspicious", "scam"]
    score: int
    reasons: list[str] = Field(description="What the checks found, strongest first.")
    verdict: Literal["scam", "ok"] | None = Field(
        default=None,
        description='What you said: "scam" or "ok" (not a scam). It decides the level.',
    )


class VerdictIn(BaseModel):
    verdict: Literal["scam", "ok"] | None = Field(
        description='"scam": it is one (it also goes to Junk). "ok": it isn\'t. None: undo.'
    )


class VerdictOut(BaseModel):
    risk: RiskOut | None
    moved_to_junk: bool = Field(description="Whether it was moved to Junk just now.")


class MessageDetail(MessageSummary):
    html: str
    remote_images: int
    remote_images_loaded: bool
    attachments: list[AttachmentOut]
    list_unsubscribe: str | None
    one_click_unsubscribe: bool = Field(
        description="The sender supports unsubscribing with one request (RFC 8058)."
    )
    authentication_results: str | None
    first_time_sender: bool = Field(description="No earlier mail from this address.")
    security: SecurityOut | None = Field(
        default=None, description="OpenPGP: whether it was encrypted and who signed it."
    )
    has_invitation: bool = Field(
        default=False,
        description="It holds a calendar invitation, reply or cancellation "
        "(see /messages/{id}/invitation).",
    )
    ai_tags: list[str]
    ai_note: str | None
    lang: str | None = Field(default=None, description="The language it's written in.")
    translation: translate_service.Offer | None = Field(
        default=None, description="Set when a translation can be offered (see /translate)."
    )
    risk: RiskOut | None = Field(
        default=None,
        description="Scam checks, when they found something (level suspicious or scam).",
    )
    suggestions: list[SuggestionBrief] = Field(description="Pending label suggestions.")
    snoozed_until: datetime | None = Field(
        default=None, description="Set while the conversation is snoozed."
    )
    scheduled: ScheduledBrief | None = Field(
        default=None, description="Set if this message is waiting to be sent later."
    )


class ActionIn(BaseModel):
    action: Action
    message_ids: list[uuid.UUID] = Field(default_factory=list, max_length=5000)
    thread_ids: list[str] = Field(default_factory=list, max_length=1000)
    mailbox_id: uuid.UUID | None = Field(
        default=None, description="The label for add_label, remove_label and move."
    )
    query: str | None = Field(
        default=None,
        max_length=1000,
        description=(
            "Act on every message matching this search (newest 10,000), in addition to "
            "any ids given. Use it for 'select all'."
        ),
    )


class ActionOut(BaseModel):
    updated: int
    capped: bool = False


# --- helpers ---------------------------------------------------------------------------


async def _mailbox_maps(
    db: DB, account_id: uuid.UUID
) -> tuple[dict[str, uuid.UUID], list[Mailbox]]:
    boxes = list(await db.scalars(select(Mailbox).where(Mailbox.account_id == account_id)))
    return {b.jmap_id: b.id for b in boxes}, boxes


def _summary(m: Message, ids: dict[str, uuid.UUID]) -> dict[str, Any]:
    return {
        "id": m.id,
        "thread_id": m.thread_jmap_id,
        "subject": m.subject,
        "preview": m.preview,
        "from": m.from_,
        "to": m.to,
        "cc": m.cc,
        "reply_to": m.reply_to,
        "sent_at": m.sent_at,
        "received_at": m.received_at,
        "is_seen": m.is_seen,
        "is_flagged": m.is_flagged,
        "is_draft": m.is_draft,
        "has_attachment": m.has_attachment,
        "size": m.size,
        "mailbox_ids": [ids[j] for j in m.mailbox_ids if j in ids],
    }


async def _risk_out(db: DB, message_id: uuid.UUID) -> RiskOut | None:
    row = await db.get(MessageRisk, message_id)
    if row is None or (row.level == "ok" and row.verdict is None):
        return None
    reasons = [str(f.get("detail", "")) for f in row.reasons][:6]
    if row.verdict == "scam":
        reasons = [risk_verdict.YOURS, *reasons][:6]
    return RiskOut(
        level=row.level,
        score=row.score,
        reasons=reasons,
        verdict=row.verdict,
    )


async def _own_message(db: DB, account: Account, message_id: uuid.UUID) -> Message:
    m = await db.get(Message, message_id)
    if m is None or m.account_id != account.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Message not found.")
    return m


# --- linking ---------------------------------------------------------------------------


@router.get("/mailbox", response_model=MailboxLink)
async def mailbox_status(principal: ReadPrincipal, db: DB) -> MailboxLink:
    """Whether this account is linked to a Stalwart mailbox, and how far sync has got."""
    account = await db.get(Account, principal.account_id)
    assert account is not None
    count = await db.scalar(
        select(func.count()).select_from(Message).where(Message.account_id == account.id)
    )
    synced = bool(
        await db.scalar(
            text("SELECT 1 FROM sync_state WHERE account_id = :a AND data_type = 'Email'"),
            {"a": account.id},
        )
    )
    return MailboxLink(
        linked=bool(account.jmap_account_id),
        email_address=account.email_address,
        message_count=count or 0,
        synced=synced,
    )


@router.post("/mailbox", response_model=MailboxLink)
async def link_mailbox(body: LinkIn, principal: WritePrincipal, db: DB, jmap: Jmap) -> MailboxLink:
    """Link this account to an existing Stalwart account, found by one of its addresses.

    Administrators only: linking gives access to that mailbox's mail.
    """
    if not principal.user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only administrators can link.")
    try:
        found = await find_account(jmap, body.address)
    except JmapError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Stalwart error: {e}") from e
    if found is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail="No mailbox on this server has that address."
        )
    return await link_found(db, jmap, principal.account_id, found)


async def link_found(
    db: AsyncSession, jmap: JmapClient, account_id: uuid.UUID, found: StalwartAccount
) -> MailboxLink:
    """Link an Ailabox account to a Stalwart account; indexing starts on its own."""
    taken = await db.scalar(
        select(Account.id).where(Account.jmap_account_id == found.id, Account.id != account_id)
    )
    if taken:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="That mailbox is already linked.")
    try:
        await link_check(jmap, found.id)
    except MailError as e:
        raise _mail_error(e) from e
    account = await db.get(Account, account_id)
    assert account is not None
    if account.jmap_account_id and account.jmap_account_id != found.id:
        # Linking a different mailbox: drop the old index.
        await db.execute(text("DELETE FROM message WHERE account_id = :a"), {"a": account.id})
        await db.execute(text("DELETE FROM mailbox WHERE account_id = :a"), {"a": account.id})
        await db.execute(text("DELETE FROM sync_state WHERE account_id = :a"), {"a": account.id})
    account.jmap_account_id = found.id
    account.stalwart_principal = found.name
    account.email_address = found.email_address
    await db.commit()
    return MailboxLink(
        linked=True, email_address=found.email_address, message_count=0, synced=False
    )


# --- reading ---------------------------------------------------------------------------


@router.get("/mailboxes", response_model=list[MailboxOut])
async def list_mailboxes(account: Linked, db: DB) -> list[MailboxOut]:
    ids, boxes = await _mailbox_maps(db, account.id)
    return [
        MailboxOut(
            id=b.id,
            name=b.name,
            role=b.role,
            parent_id=ids.get(b.parent_jmap_id) if b.parent_jmap_id else None,
            sort_order=b.sort_order,
            total=b.total_threads,
            unread=b.unread_threads,
        )
        for b in sorted(boxes, key=lambda b: (b.sort_order, b.name.lower()))
    ]


# A conversation is listed where any of its messages is (the mailbox, or the unread ones in
# it), in the order of its latest message there. It's shown whole: your replies in Sent and
# messages filed elsewhere count, and the latest of them gives the preview, as in the
# conversation you open. Trash and Spam don't, unless that's where you're looking.
# The page is chosen within the mailbox first; only its conversations are gathered whole.
_CONVERSATIONS_SQL = text(
    """
    WITH t AS (
      SELECT thread_jmap_id, max(received_at) AS last_at
      FROM message
      WHERE account_id = :a
        AND (CAST(:mb AS text) IS NULL OR CAST(:mb AS text) = ANY(mailbox_ids))
        AND (CAST(:mb AS text) IS NOT NULL OR NOT (mailbox_ids && CAST(:hidden AS varchar[])))
        AND (NOT :unread OR NOT is_seen)
      GROUP BY thread_jmap_id
    ),
    page AS (
      SELECT thread_jmap_id, last_at
      FROM t
      WHERE CAST(:cur_at AS timestamptz) IS NULL
         OR (last_at, thread_jmap_id) < (CAST(:cur_at AS timestamptz), CAST(:cur_id AS text))
      ORDER BY last_at DESC, thread_jmap_id DESC
      LIMIT :limit
    ),
    whole AS (
      SELECT thread_jmap_id,
             count(*) AS n,
             bool_or(NOT is_seen) AS unread,
             bool_or(is_flagged) AS flagged,
             bool_or(has_attachment) AS attach,
             array_agg(CASE WHEN CAST(:sent AS text) = ANY(mailbox_ids) THEN 'me'
                            ELSE coalesce(nullif("from"->0->>'name', ''), "from"->0->>'email', '')
                       END ORDER BY received_at) AS senders
      FROM message
      WHERE account_id = :a AND thread_jmap_id IN (SELECT thread_jmap_id FROM page)
        AND (CAST(:mb AS text) = ANY(mailbox_ids)
             OR NOT (mailbox_ids && CAST(:hidden AS varchar[])))
      GROUP BY thread_jmap_id
    )
    SELECT page.thread_jmap_id, page.thread_jmap_id AS list_id, page.last_at,
           latest.id AS message_id, whole.n, whole.unread, whole.flagged, whole.attach,
           whole.senders, latest.subject, latest.preview, latest."from" AS from_,
           latest."to" AS to_, latest.mailbox_ids AS latest_mailboxes
    FROM page
    JOIN whole USING (thread_jmap_id)
    JOIN LATERAL (
      SELECT id, subject, preview, "from", "to", mailbox_ids
      FROM message
      WHERE account_id = :a AND thread_jmap_id = page.thread_jmap_id
        AND (CAST(:mb AS text) = ANY(mailbox_ids)
             OR NOT (mailbox_ids && CAST(:hidden AS varchar[])))
      ORDER BY received_at DESC, id DESC
      LIMIT 1
    ) latest ON true
    ORDER BY page.last_at DESC, page.thread_jmap_id DESC
    """
)

# One message per row, for people who turn conversations off. The row's id is
# "m:<message id>", which the reader, actions and snoozing understand (see split_ids).
_MESSAGES_SQL = text(
    """
    SELECT thread_jmap_id, 'm:' || id::text AS list_id, received_at AS last_at, 1 AS n,
           NOT is_seen AS unread, is_flagged AS flagged, has_attachment AS attach,
           ARRAY[CASE WHEN CAST(:sent AS text) = ANY(mailbox_ids) THEN 'me'
                      ELSE coalesce(nullif("from"->0->>'name', ''), "from"->0->>'email', '')
                 END] AS senders,
           id AS message_id, subject, preview, "from" AS from_, "to" AS to_,
           mailbox_ids AS latest_mailboxes
    FROM message
    WHERE account_id = :a
      AND (CAST(:mb AS text) IS NULL OR CAST(:mb AS text) = ANY(mailbox_ids))
      AND (CAST(:mb AS text) IS NOT NULL OR NOT (mailbox_ids && CAST(:hidden AS varchar[])))
      AND (NOT :unread OR NOT is_seen)
      AND (CAST(:cur_at AS timestamptz) IS NULL
           OR (received_at, id) < (CAST(:cur_at AS timestamptz), CAST(:cur_id AS uuid)))
    ORDER BY received_at DESC, id DESC
    LIMIT :limit
    """
)

MESSAGE_PREFIX = "m:"


def split_ids(ids: list[str]) -> tuple[list[str], list[uuid.UUID]]:
    """List row ids: (conversation ids, message ids from "m:<id>" rows)."""
    threads: list[str] = []
    messages: list[uuid.UUID] = []
    for i in ids:
        if i.startswith(MESSAGE_PREFIX):
            try:
                messages.append(uuid.UUID(i[len(MESSAGE_PREFIX) :]))
            except ValueError:
                continue
        else:
            threads.append(i)
    return threads, messages


async def thread_ids_of(db: AsyncSession, account_id: uuid.UUID, ids: list[str]) -> list[str]:
    """The conversations list row ids belong to (snoozing works on whole conversations)."""
    threads, messages = split_ids(ids)
    if messages:
        threads += list(
            await db.scalars(
                select(Message.thread_jmap_id).where(
                    Message.account_id == account_id, Message.id.in_(messages)
                )
            )
        )
    return sorted(set(threads))


@router.get("/conversations", response_model=ConversationPage)
async def list_conversations(
    account: Linked,
    db: DB,
    mailbox_id: uuid.UUID | None = None,
    unread: bool = False,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ConversationPage:
    """Conversations (threads) in a mailbox, newest first."""
    ids, boxes = await _mailbox_maps(db, account.id)
    mb_jmap: str | None = None
    if mailbox_id is not None:
        box = next((b for b in boxes if b.id == mailbox_id), None)
        if box is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Mailbox not found.")
        mb_jmap = box.jmap_id
    grouped = (account.preferences or {}).get("conversations", True) is not False
    # The cursor is the last row's time and its conversation (or message, one per row).
    cur_at: datetime | None = None
    cur_id: str | None = None
    if cursor:
        try:
            at, cur_id = cursor.split("|", 1)
            cur_at = datetime.fromisoformat(at)
            if not grouped:
                uuid.UUID(cur_id)
        except ValueError as e:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Bad cursor.") from e
    roles = {b.role: b.jmap_id for b in boxes if b.role}
    hidden = [roles[r] for r in ("trash", "junk") if r in roles and roles[r] != mb_jmap]
    rows = (
        await db.execute(
            _CONVERSATIONS_SQL if grouped else _MESSAGES_SQL,
            {
                "a": account.id,
                "mb": mb_jmap,
                "unread": unread,
                "hidden": hidden,
                "sent": roles.get("sent"),
                "cur_at": cur_at,
                "cur_id": cur_id,
                "limit": limit,
            },
        )
    ).mappings()
    items = []
    real_threads: list[str] = []
    for r in rows:
        real_threads.append(r["thread_jmap_id"])
        senders: list[str] = []
        for s in r["senders"]:
            if s and s not in senders:
                senders.append(s)
        items.append(
            ConversationOut(
                thread_id=r["list_id"],
                message_id=r["message_id"],
                subject=r["subject"],
                preview=r["preview"],
                senders=senders[-3:],
                **{"from": r["from_"]},
                to=r["to_"],
                received_at=r["last_at"],
                count=r["n"],
                unread=r["unread"],
                flagged=r["flagged"],
                has_attachment=r["attach"],
                mailbox_ids=[ids[j] for j in r["latest_mailboxes"] if j in ids],
            )
        )
    snoozes = await later.snoozed_until(db, account.id, real_threads)
    sends = await later.scheduled_for(db, account.id, real_threads)
    for i, thread in zip(items, real_threads, strict=True):
        i.snoozed_until = snoozes.get(thread)
        i.send_at = sends.get(thread)
    last = items[-1] if items else None
    next_cursor = (
        f"{last.received_at.isoformat()}|{real_threads[-1] if grouped else last.message_id}"
        if last is not None and len(items) == limit
        else None
    )
    return ConversationPage(items=items, next_cursor=next_cursor)


@router.get("/threads/{thread_id}", response_model=list[MessageSummary])
async def get_thread(thread_id: str, account: Linked, db: DB) -> list[MessageSummary]:
    """Every message in a conversation, oldest first. A list row of one message
    ("m:<id>", with conversations turned off) gives just that message."""
    ids, _ = await _mailbox_maps(db, account.id)
    threads, messages = split_ids([thread_id])
    which = Message.id.in_(messages) if messages else Message.thread_jmap_id.in_(threads)
    msgs = await db.scalars(
        select(Message)
        .where(Message.account_id == account.id, which)
        .order_by(Message.received_at, Message.id)
    )
    result = [MessageSummary(**_summary(m, ids)) for m in msgs]
    if not result:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    return result


@router.get("/messages/{message_id}", response_model=MessageDetail)
async def get_message(
    message_id: uuid.UUID,
    account: Linked,
    db: DB,
    jmap: Jmap,
    response: Response,
    settings: AppSettings,
    images: bool = Query(False, description="Load remote images through the proxy."),
) -> MessageDetail:
    """A message with its sanitised HTML body and attachments."""
    m = await _own_message(db, account, message_id)
    assert account.jmap_account_id
    try:
        body = await fetch_body(jmap, m, account.jmap_account_id, load_remote=images)
    except MailError as e:
        raise _mail_error(e) from e
    except JmapError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Stalwart error: {e}") from e
    security = None
    decrypted: list[pgp_reading.DecryptedPart] = []
    if body.protected:
        body, security, decrypted = await pgp_reading.apply(
            body, jmap, m, account.jmap_account_id, _crypto_keys(db, account), images
        )
        sig = security.signature if security else None
        if security and security.signer_cert and sig and sig.status == "verified" and m.from_:
            # Keep an S/MIME sender's certificate, so I can write back encrypted. Only a
            # trusted one: an untrusted certificate on a forged From could take over the
            # address.
            await remember_signer(
                db, account.id, security.signer_cert, m.from_[0].get("email") or ""
            )
            await db.commit()
    ids, _ = await _mailbox_maps(db, account.id)
    response.headers["Cache-Control"] = "private, no-store"
    sender = (m.from_[0].get("email") or "").lower() if m.from_ else ""
    first_time = (
        bool(sender)
        and sender != (account.email_address or "").lower()
        and not (
            await db.scalar(
                text(
                    """
                SELECT EXISTS (
                  SELECT 1 FROM message
                  WHERE account_id = :a AND received_at < :t
                    AND lower("from"->0->>'email') = :e
                )
                """
                ),
                {"a": account.id, "t": m.received_at, "e": sender},
            )
        )
    )
    pending = (
        await db.execute(
            select(Suggestion, Mailbox.name)
            .join(Mailbox, Mailbox.id == Suggestion.mailbox_id)
            .where(Suggestion.message_id == m.id, Suggestion.status == "pending")
        )
    ).all()
    unsubscribe = body.headers.get("list-unsubscribe")
    snoozed = (await later.snoozed_until(db, account.id, [m.thread_jmap_id])).get(m.thread_jmap_id)
    held = await db.scalar(
        select(ScheduledSend).where(
            ScheduledSend.account_id == account.id, ScheduledSend.email_jmap_id == m.jmap_id
        )
    )
    return MessageDetail(
        **_summary(m, ids),
        html=body.html,
        remote_images=body.remote_images,
        remote_images_loaded=images,
        attachments=[
            AttachmentOut(
                blob_id=a.blob_id,
                name=a.name,
                type=a.type,
                size=a.size,
                url=blob_url(m.id, a.blob_id, a.name),
                download_url=blob_url(m.id, a.blob_id, a.name, download=True),
                inline=a.inline,
            )
            for a in body.attachments
        ]
        + [
            AttachmentOut(
                blob_id="",
                name=p.name,
                type=p.type,
                size=p.size,
                url=pgp_reading.decrypted_url(m.id, p.index, p.name),
                download_url=pgp_reading.decrypted_url(m.id, p.index, p.name, download=True),
                inline=p.inline,
            )
            for p in decrypted
        ],
        security=_security_out(security, sender),
        list_unsubscribe=unsubscribe,
        one_click_unsubscribe=bool(
            unsubscribe
            and "https://" in unsubscribe
            and "one-click" in (body.headers.get("list-unsubscribe-post") or "").lower()
        ),
        authentication_results=body.headers.get("authentication-results"),
        first_time_sender=first_time,
        has_invitation=body.has_invitation,
        ai_tags=list(m.ai_tags),
        ai_note=m.ai_note,
        risk=await _risk_out(db, m.id),
        lang=m.lang,
        translation=(
            None
            if security is not None
            else translate_service.offer(
                await translate_service.for_account(db, account.id, settings), settings, m.lang
            )
        ),
        suggestions=[
            SuggestionBrief(
                id=s.id,
                mailbox_id=s.mailbox_id,
                label=name,
                confidence=s.confidence,
                source=s.source,
                reason=s.reason,
            )
            for s, name in pending
        ],
        snoozed_until=snoozed,
        scheduled=ScheduledBrief(submission_id=held.submission_id, send_at=held.send_at)
        if held
        else None,
    )


INLINE_TYPES = (
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/avif",
    "application/pdf",
)


def _crypto_keys(db: DB, account: Account) -> pgp_reading.Keys:
    return pgp_reading.Keys(
        openpgp=lambda: load_keyring(db, account.id),
        smime=lambda: load_store(db, account.id),
    )


def _security_out(s: pgp_reading.Security | None, sender: str) -> SecurityOut | None:
    if s is None:
        return None
    sig = s.signature
    return SecurityOut(
        method=s.method,
        encrypted=s.encrypted,
        signature=SignatureOut(
            status=sig.status,
            fingerprint=sig.fingerprint,
            signer=sig.signer,
            matches_sender=bool(sender and sender in sig.emails),
            issuer=sig.issuer,
        )
        if sig
        else None,
        error=s.error,
    )


@router.get("/messages/{message_id}/decrypted/{index}")
async def get_decrypted_part(
    message_id: uuid.UUID,
    index: int,
    account: Linked,
    db: DB,
    jmap: Jmap,
    download: bool = False,
) -> Response:
    """An attachment or inline image inside an encrypted message, decrypted."""
    m = await _own_message(db, account, message_id)
    assert account.jmap_account_id
    try:
        data, ctype, name = await pgp_reading.decrypted_part(
            jmap, m, account.jmap_account_id, _crypto_keys(db, account), index
        )
    except (PgpError, SmimeError, JmapError) as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Attachment not found.") from e
    inline = not download and ctype in INLINE_TYPES
    safe_name = name.replace('"', "").replace("\r", "").replace("\n", "")[:200] or "attachment"
    headers = {
        **CONTENT_HEADERS,
        "Content-Disposition": (
            f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(safe_name)}"
        ),
        "Cache-Control": "private, no-store",
    }
    return Response(
        data, media_type=ctype if inline else "application/octet-stream", headers=headers
    )


@router.get("/messages/{message_id}/blobs/{blob_id}")
async def get_blob(
    message_id: uuid.UUID,
    blob_id: str,
    account: Linked,
    db: DB,
    jmap: Jmap,
    name: str = "attachment",
    download: bool = False,
) -> StreamingResponse:
    """An attachment or inline part of a message."""
    m = await _own_message(db, account, message_id)
    assert account.jmap_account_id
    if blob_id not in await message_blob_ids(jmap, m, account.jmap_account_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Attachment not found.")
    try:
        upstream = await jmap.download(account.jmap_account_id, blob_id, name)
    except JmapError as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Attachment not found.") from e
    ctype = upstream.headers.get("content-type", "application/octet-stream").split(";")[0].lower()
    inline = not download and ctype in INLINE_TYPES
    safe_name = name.replace('"', "").replace("\r", "").replace("\n", "")[:200] or "attachment"
    headers = {
        **CONTENT_HEADERS,
        "Content-Disposition": (
            f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(safe_name)}"
        ),
    }
    if "content-length" in upstream.headers:
        headers["Content-Length"] = upstream.headers["content-length"]

    async def body() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await upstream.aclose()

    return StreamingResponse(
        body(), media_type=ctype if inline else "application/octet-stream", headers=headers
    )


@router.get("/proxy/image")
async def proxy_image(principal: ReadPrincipal, u: str, s: str) -> Response:
    """Fetch a remote image for a message, hiding the reader's address from the sender."""
    if not keys.verify(s, "img", str(principal.account_id), u):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Invalid image link.")
    try:
        image = await image_proxy.fetch_image(u)
    except image_proxy.ProxyError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Image unavailable: {e}") from e
    return Response(
        image.content,
        media_type=image.content_type,
        headers={**CONTENT_HEADERS, "Cache-Control": "private, max-age=86400"},
    )


# --- changing ------------------------------------------------------------------------


@router.post("/messages/actions", response_model=ActionOut)
async def message_action(
    body: ActionIn, principal: WritePrincipal, db: DB, jmap: Jmap, settings: AppSettings
) -> ActionOut:
    """Mark, flag, archive, trash, label or move messages or whole conversations."""
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    if not body.message_ids and not body.thread_ids and not body.query:
        return ActionOut(updated=0)
    capped = False
    conditions = []
    if body.query:
        matches = await matching_messages(
            db, account.id, body.query, language=settings.search.language, limit=MAX_BULK
        )
        capped = matches.truncated
        conditions.append(Message.id.in_(matches.message_ids))
    if body.message_ids:
        conditions.append(Message.id.in_(body.message_ids))
    threads, single = split_ids(body.thread_ids)
    if threads:
        conditions.append(Message.thread_jmap_id.in_(threads))
    if single:  # list rows of one message, with conversations turned off
        conditions.append(Message.id.in_(single))
    msgs = list(
        await db.scalars(select(Message).where(Message.account_id == account.id, or_(*conditions)))
    )
    if body.action in ("flag",) and threads:
        # Flagging a conversation flags its latest message only.
        latest: dict[str, Message] = {}
        for m in msgs:
            cur = latest.get(m.thread_jmap_id)
            if cur is None or m.received_at > cur.received_at:
                latest[m.thread_jmap_id] = m
        explicit = set(body.message_ids) | set(single)
        msgs = [m for m in msgs if m.id in explicit] + [
            m for m in latest.values() if m.id not in explicit
        ]
    try:
        updated = await apply_action(
            db,
            db_engine.session_factory(),
            jmap,
            account.id,
            account.jmap_account_id,
            msgs,
            body.action,
            body.mailbox_id,
        )
    except MailError as e:
        raise _mail_error(e) from e
    except JmapError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Stalwart error: {e}") from e
    return ActionOut(updated=updated, capped=capped)


@router.post("/messages/{message_id}/verdict", response_model=VerdictOut)
async def message_verdict(
    message_id: uuid.UUID, body: VerdictIn, principal: WritePrincipal, db: DB, jmap: Jmap
) -> VerdictOut:
    """Say whether a message is a scam. Yours decides its warning from now on, and is
    kept beside the checks' own view to tune them. A scam also goes to Junk."""
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    m = await _own_message(db, account, message_id)
    await risk_verdict.set_verdict(db, m, body.verdict)
    await db.commit()
    moved = False
    junk = await db.scalar(
        select(Mailbox.jmap_id).where(Mailbox.account_id == account.id, Mailbox.role == "junk")
    )
    if body.verdict == "scam" and not (junk and junk in m.mailbox_ids):
        sessions = db_engine.session_factory()
        try:
            n = await apply_action(
                db, sessions, jmap, account.id, account.jmap_account_id, [m], "spam"
            )
            moved = bool(n)
        except (MailError, JmapError):
            # The verdict stands; the message just stays where it is.
            log.warning("Couldn't move message %s to Junk", m.id, exc_info=True)
    return VerdictOut(risk=await _risk_out(db, m.id), moved_to_junk=moved)


# --- live updates ----------------------------------------------------------------------


@router.get("/events")
async def events(request: Request, principal: ReadPrincipal) -> StreamingResponse:
    """Server-sent events: ``mail`` whenever this account's mail changes."""
    broker = request.app.state.events
    queue = broker.subscribe(principal.account_id)

    async def stream() -> AsyncIterator[str]:
        try:
            yield "retry: 5000\n: connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=25)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                types = ",".join(event.get("types", []))
                yield f'event: mail\ndata: {{"types": "{types}"}}\n\n'
        finally:
            broker.unsubscribe(principal.account_id, queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
