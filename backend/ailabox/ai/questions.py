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

# 2: payloads without the entity's name, entities that must be the same thing (none for
# marketing), deadlines only when something is lost, firing only when something is wrong.
CATALOGUE_VERSION = 2

DAY_KINDS = ["conversation", "monitor", "account", "promotional"]
URGENCIES = ["low", "normal", "high", "critical"]
EVENT_STATES = ["firing", "resolved", "info", "none"]
NEW = "new"
NONE = "none"
KNOWN_ENTITIES = 15
OPEN_ALERTS = 10

SYSTEM = (
    "\nFor a summary of the day, also answer these about the message.\n"
    "day_kind: why the user got it. conversation: a person wrote to the user personally. "
    "monitor: an alert or watch the user set up themselves (saved-search matches, price "
    "alerts, a balance below the alert they set, server, disk or build monitoring, failed "
    "runs). If the message says the user set the alert, search or threshold, it is a "
    "monitor. account: a company the user has an account with, about that account "
    "(payments, receipts, statements, security notices, renewals, changes to terms). "
    "promotional: marketing, sales, newsletters, greetings and announcements sent to all "
    "customers, fundraising, and cold pitches from strangers offering a service. When "
    "torn between conversation and anything else, choose conversation, unless it is a "
    "cold pitch.\n"
    "kind_confidence (0 to 1): how sure you are of day_kind.\n"
    "urgency: low, normal, high (needs attention today) or critical (something is wrong "
    "now: a failure, money at risk, a sign-in or change the user may not have made). "
    "Routine notices are low.\n"
    "deadline: first ask what the user loses if they do nothing by the date the message "
    "gives. Give that date (YYYY-MM-DD) only if they lose something real: a late fee, "
    "points or credit expiring, a subscription or account cancelled or closed. Otherwise "
    "empty. Nothing is lost when terms take effect, a renewal or payment goes ahead on "
    "its own, or a sale or campaign ends.\n"
    "entity: the specific thing it's about. The things already known for this sender are "
    "listed with their type. Give a listed key as choice only when this message is about "
    "exactly that thing: the same search words, the same account or card number, the "
    "same host and device, the same subscription. Another message from the same company "
    "about something else is 'new'. For promotional mail, choice is 'none'. A new label "
    "names the thing itself, short and specific: a saved search is 'saved search: ' and "
    "its exact search words; an account includes its last digits if given ('checking "
    "0002'); a device is host and device ('hal: /dev/sdq'). type is one of price, "
    "saved-search, bank-account, card, subscription, order, host-device, repository, "
    "account, other.\n"
    "payload: what this message says, in one plain line under 100 characters, without "
    "repeating the entity's label (it is shown beside it). E.g. for 'BTC price': 'Down "
    "8.25% to $45,025.91 in 4 hours'; for 'saved search: epyc 7742': '3 new, from "
    "$899.00'; for 'Venmo account': 'Paid Jordan $350.00'. No links, no phone numbers, "
    "no greetings.\n"
    "event_state: firing when something is wrong and stays wrong until a later message "
    "says otherwise (a failed build, job or backup, a disk error, a balance below the "
    "user's threshold, a sign-in the user may not recognise); resolved when this message "
    "says such a thing is fixed; info for other alerts and readings (price moves, search "
    "matches); none for everything else. resolves: if this clears one of the open alerts "
    "listed for this sender, its key; otherwise empty.\n"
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
            "choice": {"type": "string", "description": "A listed key, 'new' or 'none'."},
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
            select(
                MessageRecord.entity_key,
                func.max(MessageRecord.entity_type),
                func.max(MessageRecord.entity_label),
            )
            .where(
                MessageRecord.account_id == account_id,
                MessageRecord.entity_key.like(prefix),
                # Marketing has no entities (records.build); older records may.
                MessageRecord.kind.is_distinct_from("promotional"),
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
    lines = ["Known things for this sender (key (type): label):"]
    lines += [f"- {k} ({kind or 'other'}): {label}" for k, kind, label in known] or ["- none yet"]
    lines.append("Open alerts for this sender (key: last line):")
    lines += [f"- {k}: {payload}" for k, payload in firing] or ["- none"]
    return "\n".join(lines)
