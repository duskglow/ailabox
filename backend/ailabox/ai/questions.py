"""The Day View question catalogue: what the classifier asks about each message.

These are prompts: the wording decides the answers as much as the model does
(design/DECISIONS.md, phase 0). They live here, in one place, versioned. Each record
notes the version that made it, and a change to the wording means a new version, checked
against the invented day and real mail before it ships.

The questions ride along with the classifier's one call per message (ai/classify.py):
the system text gains ``SYSTEM``, the prompt gains ``context()``, and the schema gains
``PROPERTIES``.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox.db.models import MessageRecord
from ailabox.risk.checks import registrable

CATALOGUE_VERSION = 1

DAY_KINDS = ["conversation", "monitor", "account", "promotional"]
URGENCIES = ["low", "normal", "high", "critical"]
EVENT_STATES = ["firing", "resolved", "info", "none"]
NEW = "new"
KNOWN_ENTITIES = 15
OPEN_ALERTS = 10

SYSTEM = (
    "\nFor a summary of the day, also answer these about the message.\n"
    "day_kind: why the user got it. conversation: a person wrote to the user. monitor: an "
    "alert the user set up (saved-search matches, price alerts, balance thresholds, server "
    "or disk monitoring). account: a company the user has an account with, about that "
    "account (payments, receipts, security notices, statements, expiring points, "
    "renewals). promotional: marketing, sales, newsletters. When torn between "
    "conversation and anything else, choose conversation.\n"
    "kind_confidence (0 to 1): how sure you are of day_kind.\n"
    "urgency: low, normal, high (needs attention today) or critical (something is wrong "
    "now: a security alert, a failure, money at risk).\n"
    "deadline: the date (YYYY-MM-DD) by which ignoring it has a real consequence (a bill "
    "due, points expiring, an account closing), or empty. A sale ending is not one.\n"
    "payload: the one thing this message says, in one plain line under 100 characters, "
    "e.g. 'BTC down 8.25% to $45,025.91 in 4 hours' or 'Paid Jordan $350.00'. No links, no "
    "phone numbers, no greetings.\n"
    "entity: what it's about. If it's one of the known things listed for this sender, "
    "give its key as choice; otherwise choice is 'new', with a short label (e.g. 'BTC "
    "price', 'saved search: epyc 7742', 'checking account', 'disk /dev/sdq on hal') and a "
    "type (e.g. price, saved-search, bank-account, host-device, order, account).\n"
    "event_state: for alerts and security notices, firing (something is wrong or needs "
    "checking), resolved (it's fixed) or info; otherwise none. resolves: if this clears "
    "one of the open alerts listed for this sender, its key; otherwise empty.\n"
    "reading: for a monitor, the value that is the point (a price, a balance, a count, a "
    "percentage change and its time window) or the matching items; otherwise empty.\n"
    "asks: for a conversation, each question or request put to the user, one short line "
    "each; otherwise empty.\n"
)

_READING = {
    "type": "object",
    "properties": {
        "value": {"type": ["number", "null"]},
        "unit": {"type": "string"},
        "delta_pct": {"type": ["number", "null"]},
        "window": {"type": "string"},
        "items": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["value", "unit", "delta_pct", "window", "items"],
    "additionalProperties": False,
}

PROPERTIES: dict[str, Any] = {
    "day_kind": {"type": "string", "enum": DAY_KINDS},
    "kind_confidence": {"type": "number"},
    "urgency": {"type": "string", "enum": URGENCIES},
    "deadline": {"type": "string", "description": "YYYY-MM-DD, or empty."},
    "payload": {"type": "string"},
    "entity": {
        "type": "object",
        "properties": {
            "choice": {"type": "string", "description": "A listed key, or 'new'."},
            "label": {"type": "string"},
            "type": {"type": "string"},
        },
        "required": ["choice", "label", "type"],
        "additionalProperties": False,
    },
    "event_state": {"type": "string", "enum": EVENT_STATES},
    "resolves": {"type": "string", "description": "A listed open alert's key, or empty."},
    "reading": {"anyOf": [_READING, {"type": "null"}]},
    "asks": {"type": "array", "items": {"type": "string"}},
}
REQUIRED = list(PROPERTIES)


def sender_domain(email: str) -> str:
    """The registrable domain entities of this sender are keyed under."""
    domain = email.rsplit("@", 1)[-1].lower() if "@" in email else ""
    return registrable(domain) or domain


async def context(db: AsyncSession, account_id: uuid.UUID, sender_email: str) -> str:
    """The known things and open alerts for this sender, for the model to choose from."""
    domain = sender_domain(sender_email)
    if not domain:
        return ""
    prefix = f"{domain}:%"
    known = (
        await db.execute(
            select(MessageRecord.entity_key, func.max(MessageRecord.entity_label))
            .where(
                MessageRecord.account_id == account_id,
                MessageRecord.entity_key.like(prefix),
            )
            .group_by(MessageRecord.entity_key)
            .order_by(func.max(MessageRecord.received_at).desc())
            .limit(KNOWN_ENTITIES)
        )
    ).all()
    firing = (
        await db.execute(
            select(MessageRecord.entity_key, func.max(MessageRecord.payload))
            .where(
                MessageRecord.account_id == account_id,
                MessageRecord.entity_key.like(prefix),
                MessageRecord.event_state == "firing",
            )
            .group_by(MessageRecord.entity_key)
            .order_by(func.max(MessageRecord.received_at).desc())
            .limit(OPEN_ALERTS)
        )
    ).all()
    lines = ["Known things for this sender (key: label):"]
    lines += [f"- {k}: {label}" for k, label in known] or ["- none yet"]
    lines.append("Open alerts for this sender (key: last line):")
    lines += [f"- {k}: {payload}" for k, payload in firing] or ["- none"]
    return "\n".join(lines)
