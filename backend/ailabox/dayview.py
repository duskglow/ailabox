"""Day View's day cards: each day's mail, read from the stored records (ailabox/ai/records.py).

One card per calendar day in your time zone, newest first, the last 30 days. Sections
follow design/day-view.md §6.1; empty ones are left out. Every line carries the
messages behind it, and nothing here comes from a model's output at the time of asking:
the records were made (and their text cleaned) when the mail arrived.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox.ai.records import footer
from ailabox.brief import zone
from ailabox.db.models import utcnow

DAYS = 30  # as far back as records go (sync/engine.py RECORD_DAYS)
MAX_COUNT = 14
SUBJECT_MAX = 120
MINUS = "\N{MINUS SIGN}"
NO_WINDOW = {"none", "n/a", "na", "null", "unknown", "-"}

URGENCY_RANK = {"critical": 3, "high": 2, "normal": 1, "low": 0}

# (key, heading, emoji): §6.1's order. "unsorted" lists what no model sorted, so every
# message is reachable from its day; spam and likely scams are reached from the footer.
SECTIONS = [
    ("needs_you", "Needs you", "❗"),
    ("watches", "Watches", "🔔"),
    ("accounts", "Accounts", "🏦"),
    ("conversations", "Conversations", "💬"),
    ("ticker", "Ticker", "🛍️"),
    ("self", "From you", "📝"),
    ("unsorted", "Not sorted", "❔"),
]

_SQL = text(
    """
    SELECT m.id, m.thread_jmap_id, m.subject, m.received_at,
           coalesce(nullif(m."from"->0->>'name', ''), m."from"->0->>'email', '') AS sender,
           r.message_id IS NOT NULL AS has_record,
           r.status, r.kind, r.trust, r.needs_you, r.urgency, r.deadline,
           r.entity_key, r.entity_label, r.entity_type, r.payload, r.event_state,
           r.reading, r.asks
    FROM message m
    LEFT JOIN message_record r ON r.message_id = m.id
    WHERE m.account_id = :a AND m.received_at >= :start AND m.received_at < :end
      AND NOT m.is_draft
      AND NOT (cardinality(m.mailbox_ids) > 0 AND m.mailbox_ids <@ CAST(ARRAY(
            SELECT jmap_id FROM mailbox WHERE account_id = :a AND role IN ('sent', 'drafts'))
            AS varchar[]))
    ORDER BY m.received_at
    """
)


@dataclass
class Ref:
    message_id: uuid.UUID
    thread_id: str
    subject: str
    sender: str
    received_at: datetime


@dataclass
class Line:
    text: str
    label: str = ""
    detail: str = ""
    sender: str = ""
    urgency: str | None = None
    deadline: date | None = None
    state: str | None = None
    trust: str | None = None
    received_at: datetime | None = None
    refs: list[Ref] = field(default_factory=list)


@dataclass
class Section:
    key: str
    title: str
    emoji: str
    lines: list[Line]


@dataclass
class Card:
    day: date
    sections: list[Section]
    footer: str
    total: int
    counts: dict[str, int]
    footer_refs: dict[str, list[Ref]]


def window(tz: str | None, before: date | None, count: int, now: datetime | None = None) -> (
    tuple[list[date], date | None]
):  # fmt: skip
    """The days to show, newest first, and the ``before`` that pages to earlier ones."""
    today = (now or utcnow()).astimezone(zone(tz)).date()
    oldest = today - timedelta(days=DAYS - 1)
    newest = min(today, (before or today + timedelta(days=1)) - timedelta(days=1))
    count = max(1, min(count, MAX_COUNT))
    days = [newest - timedelta(days=i) for i in range(count)]
    days = [d for d in days if d >= oldest]
    earlier = days[-1] if days and days[-1] > oldest else None
    return days, earlier


def reading_text(reading: dict[str, Any] | None) -> str:
    """A monitor's reading in a few words: "45,025.91 USD (-8.25% over 4h)"."""
    if not reading or reading.get("value") is None:
        return ""
    value = reading["value"]
    shown = f"{value:,.2f}".rstrip("0").rstrip(".") if isinstance(value, float) else f"{value:,}"
    unit = reading.get("unit") or ""
    out = f"{shown} {unit}".strip()
    # Models fill in a change of 0 and windows like "none" when there's nothing to say;
    # a window means something only with a change.
    d = float(reading.get("delta_pct") or 0)
    if not d:
        return out
    change = f"{'+' if d > 0 else MINUS}{abs(d):g}%"
    window = str(reading.get("window") or "").strip()
    if window and window.lower() not in NO_WINDOW:
        change += f" over {window}"
    return f"{out} ({change})"


def _subject(r: Any) -> str:
    return (r["subject"] or "(no subject)")[:SUBJECT_MAX]


def _ref(r: Any) -> Ref:
    return Ref(r["id"], r["thread_jmap_id"], _subject(r), r["sender"], r["received_at"])


def _line(r: Any) -> Line:
    return Line(
        text=r["payload"] or _subject(r),
        label=r["entity_label"] or "",
        # Readings belong to alerts; on other mail models invent them (an order number).
        detail=reading_text(r["reading"]) if r["kind"] == "monitor" else "",
        sender=r["sender"],
        urgency=r["urgency"],
        deadline=r["deadline"],
        state=r["event_state"] if r["event_state"] in ("firing", "resolved") else None,
        trust=r["trust"],
        received_at=r["received_at"],
        refs=[_ref(r)],
    )


def _grouped(rows: list[Any]) -> list[Line]:
    """One line per entity (rows in time order): the latest wins, the rest are its refs.
    Rows without an entity get a line each. Newest first."""
    by: dict[str, Line] = {}
    lines: list[Line] = []
    for r in rows:
        key = r["entity_key"]
        line = _line(r)
        if not key:
            lines.append(line)
            continue
        earlier = by.get(key)
        if earlier is not None:
            line.refs = earlier.refs + line.refs
            line.detail = line.detail or earlier.detail
            lines.remove(earlier)
        by[key] = line
        lines.append(line)
    return sorted(lines, key=lambda x: x.received_at or datetime.min, reverse=True)


def card(day: date, rows: list[Any]) -> Card:
    """One day's card from its messages and records (in time order)."""
    counts: dict[str, int] = {}
    footer_refs: dict[str, list[Ref]] = {}
    groups: dict[str, list[Any]] = {k: [] for k, _, _ in SECTIONS}
    for r in rows:
        status = r["status"] if r["has_record"] else "missing"
        counts[status] = counts.get(status, 0) + 1
        if status in ("scam", "spam", "unclassified", "unread", "missing"):
            footer_refs.setdefault(status, []).append(_ref(r))
        if status == "classified":
            # Suspicious mail never asks something of you; it stays in its section, with
            # its warning.
            if r["trust"] != "suspicious" and (
                r["needs_you"] or r["urgency"] in ("high", "critical")
            ):
                groups["needs_you"].append(r)
            elif r["kind"] == "monitor":
                groups["watches"].append(r)
            elif r["kind"] == "account":
                groups["accounts"].append(r)
            elif r["kind"] == "conversation":
                groups["conversations"].append(r)
            elif r["kind"] == "promotional":
                groups["ticker"].append(r)
            else:
                groups["unsorted"].append(r)
        elif status == "self":
            groups["self"].append(r)
        elif status in ("unclassified", "unread", "missing"):
            groups["unsorted"].append(r)

    sections: list[Section] = []
    for key, title, emoji in SECTIONS:
        rows_ = groups[key]
        if not rows_:
            continue
        if key == "needs_you":
            # A RAID alert repeating all day is one line, its latest message's.
            lines = sorted(
                _grouped(rows_),
                key=lambda x: (URGENCY_RANK.get(x.urgency or "", 1), x.received_at or datetime.min),
                reverse=True,
            )
        elif key in ("watches", "accounts"):
            lines = _grouped(rows_)
        elif key == "conversations":
            lines = []
            for r in reversed(rows_):
                line = _line(r)
                asks = r["asks"] or []
                line.detail = asks[0] if asks else ""
                lines.append(line)
        elif key == "ticker":
            lines = [_line(r) for r in reversed(rows_)]
            for line in lines:
                line.label, line.detail = "", ""
        elif key == "self":
            n = len(rows_)
            lines = [Line(text=f"{n} note{'s' if n != 1 else ''} to yourself",
                          refs=[_ref(r) for r in rows_])]  # fmt: skip
        else:
            lines = [
                Line(text=_subject(r), sender=r["sender"], received_at=r["received_at"],
                     refs=[_ref(r)])
                for r in reversed(rows_)
            ]  # fmt: skip
        sections.append(Section(key, title, emoji, lines))
    total = len(rows)
    return Card(
        day=day,
        sections=sections,
        footer=footer(counts, total) if total else "No mail",
        total=total,
        counts=counts,
        footer_refs=footer_refs,
    )


async def cards(db: AsyncSession, account_id: uuid.UUID, tz: str | None, days: list[date]) -> (
    list[Card]
):  # fmt: skip
    """Cards for these days (newest first), from one query over the whole range."""
    if not days:
        return []
    z = zone(tz)
    start = datetime.combine(min(days), time.min, tzinfo=z)
    end = datetime.combine(max(days) + timedelta(days=1), time.min, tzinfo=z)
    rows = (await db.execute(_SQL, {"a": account_id, "start": start, "end": end})).mappings()
    by_day: dict[date, list[Any]] = {d: [] for d in days}
    for r in rows:
        d = r["received_at"].astimezone(z).date()
        if d in by_day:
            by_day[d].append(r)
    return [card(d, by_day[d]) for d in days]
