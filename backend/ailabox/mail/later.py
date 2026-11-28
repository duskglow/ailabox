"""Snooze and send later.

**Snooze** moves a conversation out of the inbox into the Snoozed folder (a mailbox with
the ``snoozed`` role, so IMAP clients see it too) and records when it should come back.
The worker brings it back to the inbox, unread, when that time comes, or earlier if a
reply arrives in the conversation. If you move it out of Snoozed yourself, the snooze
is dropped.

**Send later** holds a message on the mail server with FUTURERELEASE (``HOLDUNTIL``);
see ``api/v1/compose.py``. It waits in the Scheduled folder. Once the server reports it
sent, the worker moves it to Sent. Deleting it from Scheduled before then cancels it.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ailabox.db.models import Mailbox, Message, ScheduledSend, Snooze, utcnow
from ailabox.jmap.client import JmapClient
from ailabox.mail.service import apply_action

log = logging.getLogger(__name__)

SUBMIT_USING = (
    "urn:ietf:params:jmap:core",
    "urn:ietf:params:jmap:mail",
    "urn:ietf:params:jmap:submission",
)
MAX_SNOOZE = timedelta(days=366)
# A snooze whose messages have all left Snoozed is dropped, but not straight away: the
# index may briefly lag behind a snooze that was just made.
SETTLE = timedelta(minutes=2)


async def _role(db: AsyncSession, account_id: uuid.UUID, role: str) -> str | None:
    return await db.scalar(
        select(Mailbox.jmap_id).where(Mailbox.account_id == account_id, Mailbox.role == role)
    )


async def snooze(
    db: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    jmap: JmapClient,
    account_id: uuid.UUID,
    jmap_account: str,
    thread_ids: list[str],
    wake_at: datetime,
) -> int:
    """Snooze whole conversations until ``wake_at``. Returns messages moved."""
    msgs = list(
        await db.scalars(
            select(Message).where(
                Message.account_id == account_id, Message.thread_jmap_id.in_(thread_ids)
            )
        )
    )
    moved = await apply_action(db, sessionmaker, jmap, account_id, jmap_account, msgs, "snooze")
    now = utcnow()
    for thread in {m.thread_jmap_id for m in msgs}:
        stmt = insert(Snooze).values(
            account_id=account_id, thread_jmap_id=thread, wake_at=wake_at, created_at=now
        )
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=["account_id", "thread_jmap_id"],
                set_={"wake_at": wake_at, "created_at": now},
            )
        )
    await db.commit()
    return moved


async def unsnooze(
    db: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    jmap: JmapClient,
    account_id: uuid.UUID,
    jmap_account: str,
    thread_ids: list[str],
    mark_unread: bool = False,
) -> int:
    """Return snoozed conversations to the inbox now."""
    msgs = list(
        await db.scalars(
            select(Message).where(
                Message.account_id == account_id, Message.thread_jmap_id.in_(thread_ids)
            )
        )
    )
    moved = await apply_action(db, sessionmaker, jmap, account_id, jmap_account, msgs, "unsnooze")
    if mark_unread and moved:
        latest: dict[str, Message] = {}
        for m in msgs:
            if m.is_draft:
                continue
            cur = latest.get(m.thread_jmap_id)
            if cur is None or m.received_at > cur.received_at:
                latest[m.thread_jmap_id] = m
        await apply_action(
            db, sessionmaker, jmap, account_id, jmap_account, list(latest.values()), "unread"
        )
    await db.execute(
        delete(Snooze).where(Snooze.account_id == account_id, Snooze.thread_jmap_id.in_(thread_ids))
    )
    await db.commit()
    return moved


async def snoozed_until(
    db: AsyncSession, account_id: uuid.UUID, thread_ids: list[str]
) -> dict[str, datetime]:
    if not thread_ids:
        return {}
    rows = await db.execute(
        select(Snooze.thread_jmap_id, Snooze.wake_at).where(
            Snooze.account_id == account_id, Snooze.thread_jmap_id.in_(thread_ids)
        )
    )
    return {t: w for t, w in rows.all()}


async def scheduled_for(
    db: AsyncSession, account_id: uuid.UUID, thread_ids: list[str]
) -> dict[str, datetime]:
    """Earliest pending send time per conversation."""
    if not thread_ids:
        return {}
    rows = await db.execute(
        select(ScheduledSend.thread_jmap_id, ScheduledSend.send_at).where(
            ScheduledSend.account_id == account_id, ScheduledSend.thread_jmap_id.in_(thread_ids)
        )
    )
    out: dict[str, datetime] = {}
    for t, at in rows.all():
        if t not in out or at < out[t]:
            out[t] = at
    return out


async def _wake_snoozes(
    db: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    jmap: JmapClient,
    account_id: uuid.UUID,
    jmap_account: str,
) -> int:
    snoozed_box = await _role(db, account_id, "snoozed")
    inbox = await _role(db, account_id, "inbox")
    now = utcnow()
    rows = (
        await db.execute(
            text(
                """
                SELECT s.thread_jmap_id,
                       s.wake_at <= :now AS due,
                       EXISTS (SELECT 1 FROM message m
                               WHERE m.account_id = s.account_id
                                 AND m.thread_jmap_id = s.thread_jmap_id
                                 AND m.received_at > s.created_at
                                 AND CAST(:inbox AS varchar) = ANY(m.mailbox_ids)) AS replied,
                       EXISTS (SELECT 1 FROM message m
                               WHERE m.account_id = s.account_id
                                 AND m.thread_jmap_id = s.thread_jmap_id
                                 AND CAST(:snoozed AS varchar) = ANY(m.mailbox_ids)) AS still,
                       s.created_at < :settled AS settled
                FROM snooze s WHERE s.account_id = :a
                """
            ),
            {
                "a": account_id,
                "now": now,
                "inbox": inbox or "",
                "snoozed": snoozed_box or "",
                "settled": now - SETTLE,
            },
        )
    ).all()
    wake = [r.thread_jmap_id for r in rows if r.still and (r.due or r.replied)]
    gone = [r.thread_jmap_id for r in rows if not r.still and r.settled]
    if gone:  # moved out of Snoozed by hand (or elsewhere): forget the snooze
        await db.execute(
            delete(Snooze).where(Snooze.account_id == account_id, Snooze.thread_jmap_id.in_(gone))
        )
        await db.commit()
    if wake:
        await unsnooze(db, sessionmaker, jmap, account_id, jmap_account, wake, mark_unread=True)
        log.info("Account %s: %d snoozed conversations back in the inbox", account_id, len(wake))
    return len(wake)


async def _settle_scheduled(
    db: AsyncSession, jmap: JmapClient, account_id: uuid.UUID, jmap_account: str
) -> int:
    rows = list(
        await db.scalars(select(ScheduledSend).where(ScheduledSend.account_id == account_id))
    )
    if not rows:
        return 0
    now = utcnow()
    scheduled_box = await _role(db, account_id, "scheduled")
    sent_box = await _role(db, account_id, "sent")
    trash_box = await _role(db, account_id, "trash")
    locations = {
        j: boxes
        for j, boxes in (
            await db.execute(
                select(Message.jmap_id, Message.mailbox_ids).where(
                    Message.account_id == account_id,
                    Message.jmap_id.in_([r.email_jmap_id for r in rows]),
                )
            )
        ).all()
    }
    got = await jmap.call(
        "EmailSubmission/get",
        {"accountId": jmap_account, "ids": [r.submission_id for r in rows]},
        SUBMIT_USING,
    )
    status = {s["id"]: s.get("undoStatus") for s in got.get("list", [])}
    done: list[str] = []
    moves: dict[str, dict[str, bool | None]] = {}
    cancels: dict[str, dict[str, str]] = {}
    for r in rows:
        st = status.get(r.submission_id)
        boxes = locations.get(r.email_jmap_id)
        if st is None or st == "canceled":
            done.append(r.submission_id)
        elif st == "final":
            done.append(r.submission_id)
            if scheduled_box and sent_box and boxes is not None and scheduled_box in boxes:
                moves[r.email_jmap_id] = {
                    f"mailboxIds/{scheduled_box}": None,
                    f"mailboxIds/{sent_box}": True,
                }
        elif (
            st == "pending"
            and r.send_at > now
            and (boxes is None or (trash_box is not None and trash_box in boxes))
        ):
            # Deleted while waiting: don't send it.
            cancels[r.submission_id] = {"undoStatus": "canceled"}
            done.append(r.submission_id)
    if cancels:
        await jmap.call(
            "EmailSubmission/set", {"accountId": jmap_account, "update": cancels}, SUBMIT_USING
        )
        log.info("Account %s: cancelled %d deleted scheduled messages", account_id, len(cancels))
    if moves:
        await jmap.call("Email/set", {"accountId": jmap_account, "update": moves})
    if done:
        await db.execute(
            delete(ScheduledSend).where(
                ScheduledSend.account_id == account_id, ScheduledSend.submission_id.in_(done)
            )
        )
        await db.commit()
    return len(done)


async def run_due(
    jmap: JmapClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    account_id: uuid.UUID,
    jmap_account: str,
) -> int:
    """Wake snoozed conversations and tidy up scheduled sends. Returns how many changed."""
    async with sessionmaker() as db:
        woke = await _wake_snoozes(db, sessionmaker, jmap, account_id, jmap_account)
        settled = await _settle_scheduled(db, jmap, account_id, jmap_account)
    return woke + settled
