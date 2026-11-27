"""Notify devices about new mail.

New inbox mail is marked ``push_pending`` as it syncs. Once rules have run on it, the
worker sends one notification per batch to each of the account's devices, for mail
that is still in the inbox and unread. A rule that archives or reads a message keeps it
quiet.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from neutron.config import Settings
from neutron.db.models import Account, Mailbox, Message, PushSubscription
from neutron.push import webpush

log = logging.getLogger(__name__)

MAX_FAILURES = 20


@dataclass
class PushPrefs:
    details: bool = True  # show sender and subject (on the lock screen, too)


def push_settings(account: Account) -> PushPrefs:
    stored = (account.preferences or {}).get("push") or {}
    return PushPrefs(details=bool(stored.get("details", True)))


def vapid_subject(settings: Settings) -> str:
    """Who to contact about this sender, for push services. The server's URL: no
    personal address goes to them."""
    url = settings.server.public_url.rstrip("/")
    return url if url.startswith("https://") else "https://localhost"


def _sender(m: Message) -> str:
    first = (m.from_ or [{}])[0]
    return str(first.get("name") or first.get("email") or "Someone")


def build(messages: list[Message], unread: int, details: bool) -> dict[str, Any]:
    """The notification for a batch of new messages."""
    n = len(messages)
    if not details:
        title, body = "New mail", f"{n} new message{'s' if n != 1 else ''}"
    elif n == 1:
        m = messages[0]
        title, body = _sender(messages[0]), m.subject or "(no subject)"
    else:
        names: list[str] = []
        for m in messages:
            if _sender(m) not in names:
                names.append(_sender(m))
        title = f"{n} new messages"
        body = ", ".join(names[:5]) + (" and others" if len(names) > 5 else "")
    out: dict[str, Any] = {"title": title[:120], "body": body[:240], "unread": unread}
    if n == 1:
        out["thread"] = messages[0].thread_jmap_id
    return out


async def deliver(
    db: AsyncSession,
    settings: Settings,
    account_id: uuid.UUID,
    message: dict[str, Any],
    client: httpx.AsyncClient | None = None,
) -> tuple[int, int]:
    """Send a notification to every device of the account. Returns (sent, failed)."""
    subs = list(
        await db.scalars(select(PushSubscription).where(PushSubscription.account_id == account_id))
    )
    if not subs:
        return 0, 0
    vapid = await webpush.load_vapid(db)
    subject = vapid_subject(settings)
    sent = failed = 0
    for sub in subs:
        try:
            await webpush.send(
                vapid, subject, sub.endpoint, sub.p256dh, sub.auth, message, client=client
            )
        except webpush.PushGone:
            await db.execute(delete(PushSubscription).where(PushSubscription.id == sub.id))
            failed += 1
            continue
        except Exception as e:
            log.warning("Push to a device of account %s failed: %s", account_id, e)
            sub.failures += 1
            if sub.failures >= MAX_FAILURES:
                await db.execute(delete(PushSubscription).where(PushSubscription.id == sub.id))
            failed += 1
            continue
        sub.failures = 0
        sub.last_sent_at = datetime.now(UTC)
        sent += 1
    await db.commit()
    return sent, failed


async def notify_pending(
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    account_id: uuid.UUID,
    client: httpx.AsyncClient | None = None,
) -> int:
    """Notify devices about new mail that rules are done with. Returns messages handled."""
    async with sessionmaker() as db:
        pending = list(
            await db.scalars(
                select(Message)
                .where(
                    Message.account_id == account_id,
                    Message.push_pending.is_(True),
                    Message.rules_pending.is_(False),
                )
                .order_by(Message.received_at)
                .limit(100)
            )
        )
        if not pending:
            return 0
        await db.execute(
            update(Message)
            .where(Message.id.in_([m.id for m in pending]))
            .values(push_pending=False)
        )
        await db.commit()
        inbox = await db.scalar(
            select(Mailbox).where(Mailbox.account_id == account_id, Mailbox.role == "inbox")
        )
        fresh = [
            m
            for m in pending
            if inbox is not None
            and inbox.jmap_id in m.mailbox_ids
            and not m.is_seen
            and not m.is_draft
        ]
        account = await db.get(Account, account_id)
        if not fresh or account is None:
            return len(pending)
        message = build(fresh, inbox.unread_threads if inbox else 0, push_settings(account).details)
        await deliver(db, settings, account_id, message, client)
        return len(pending)
