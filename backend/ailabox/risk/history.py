"""What your own mail says about a sender.

A general model doesn't know that "Chase" has written to you 214 times from chase.com;
your mailbox does. Two signals:

- **first contact**: nothing has come from this address before (a weak signal alone);
- **borrowed name**: the display name has come to you several times before, always
  from one other domain, and never from this one.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox.db.models import SENDER_NAME_SQL
from ailabox.risk.checks import Finding, Known, registrable

KNOWN_MIN_MESSAGES = 3  # a domain counts as one you know after this many messages
KNOWN_LIMIT = 5000
KNOWN_TTL = 3600.0
NAME_MIN_MESSAGES = 3  # a name counts as belonging to a domain after this many
GENERIC_NAME_DOMAINS = 3  # names used by this many domains are generic ("Support")
MIN_NAME_CHARS = 4

# The sender's display name, as compared here (an expression index matches it exactly).
NAME_SQL = SENDER_NAME_SQL

_known: dict[uuid.UUID, tuple[float, Known]] = {}


async def known_domains(db: AsyncSession, account_id: uuid.UUID) -> Known:
    """Domains you regularly get mail from (not ones you've called spam), plus brands."""
    cached = _known.get(account_id)
    if cached and time.monotonic() - cached[0] < KNOWN_TTL:
        return cached[1]
    rows = await db.execute(
        text(
            """
            SELECT m.sender_domain FROM message m
            WHERE m.account_id = :a AND m.sender_domain <> ''
              AND NOT EXISTS (SELECT 1 FROM sender_decision d
                              WHERE d.account_id = m.account_id AND d.decision = 'spam'
                                AND d.key IN (m.sender_domain, m.sender_email))
            GROUP BY m.sender_domain HAVING count(*) >= :n
            ORDER BY count(*) DESC LIMIT :lim
            """
        ),
        {"a": account_id, "n": KNOWN_MIN_MESSAGES, "lim": KNOWN_LIMIT},
    )
    regular = [registrable(r[0]) for r in rows]
    # Your own domains: your address, and the ones you send from. Phishing loves to
    # imitate them ("your mailbox will be suspended"), and you may get little mail
    # from them yourself.
    own = await db.execute(
        text(
            """
            SELECT split_part(a.email_address, '@', 2) FROM account a
            WHERE a.id = :a AND a.email_address LIKE '%@%'
            UNION
            SELECT DISTINCT m.sender_domain FROM message m
            JOIN mailbox b ON b.account_id = m.account_id AND b.role = 'sent'
                          AND b.jmap_id = ANY (m.mailbox_ids)
            WHERE m.account_id = :a AND m.sender_domain <> ''
            LIMIT 50
            """
        ),
        {"a": account_id},
    )
    regular += [registrable(r[0].lower()) for r in own if r[0]]
    known = Known.build(regular)
    _known[account_id] = (time.monotonic(), known)
    return known


@dataclass
class Sender:
    message_id: uuid.UUID
    email: str
    domain: str
    name: str
    received_at: datetime


async def history_findings(
    db: AsyncSession, account_id: uuid.UUID, senders: list[Sender]
) -> dict[uuid.UUID, list[Finding]]:
    out: dict[uuid.UUID, list[Finding]] = {s.message_id: [] for s in senders}
    if not senders:
        return out
    emails = sorted({s.email for s in senders if s.email})
    firsts = {
        r[0]: r[1]
        for r in await db.execute(
            text(
                "SELECT sender_email, min(received_at) FROM message "
                "WHERE account_id = :a AND sender_email = ANY(CAST(:e AS text[])) "
                "GROUP BY sender_email"
            ),
            {"a": account_id, "e": emails},
        )
    }
    names = sorted({_name(s) for s in senders} - {""})
    by_name: dict[str, dict[str, int]] = {}
    if names:
        rows = await db.execute(
            text(
                f"SELECT {NAME_SQL} AS n, sender_domain, count(*) FROM message "  # noqa: S608
                f"WHERE account_id = :a AND {NAME_SQL} = ANY(CAST(:names AS text[])) "
                "GROUP BY 1, 2"
            ),
            {"a": account_id, "names": names},
        )
        for n, domain, count in rows:
            reg = registrable(domain) if domain else ""
            if reg:
                by_name.setdefault(n, {})
                by_name[n][reg] = by_name[n].get(reg, 0) + int(count)
    for s in senders:
        found = out[s.message_id]
        first = firsts.get(s.email)
        if s.email and (first is None or first >= s.received_at):
            found.append(Finding("first_contact", 10, "It's the first message from this address."))
        name = _name(s)
        domains = dict(by_name.get(name, {}))
        reg = registrable(s.domain) if s.domain else ""
        if not name or not reg:
            continue
        own = domains.pop(reg, 0) - 1  # not counting this message
        regular = {d: c for d, c in domains.items() if c >= NAME_MIN_MESSAGES}
        if own <= 0 and len(regular) == 1 and len(domains) < GENERIC_NAME_DOMAINS:
            other, count = next(iter(regular.items()))
            found.append(
                Finding(
                    "borrowed_name",
                    30,
                    f'Mail signed "{s.name.strip()[:60]}" has come from {other} {count} times '
                    f"before; this is the first from {reg}.",
                    hard=True,
                )
            )
    return out


def _name(s: Sender) -> str:
    name = " ".join(s.name.lower().split())
    local = s.email.split("@", 1)[0].lower()
    if len(name) < MIN_NAME_CHARS or name == local or name == s.email.lower() or "@" in name:
        return ""
    return name[:200]
