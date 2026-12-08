"""Day View records: what each received message is (design/day-view.md §4).

Every received message gets a ``MessageRecord``, so a day's mail can always be counted
from records alone, and nothing disappears silently. Its ``status``:

- ``spam``: the junk mailbox, marked junk, a sender you called spam, or the learned
  junk detector is sure;
- ``scam``: the scam checks call it a likely scam. Nothing the model wrote is kept;
- ``self``: from one of your own addresses, and the checks found nothing wrong;
- ``unread``: no model read it (you don't let it, there's none, or it failed);
- ``unclassified``: the model wasn't sure enough of its kind;
- ``classified``: with a kind, and everything Day View shows.

The model answers the questions (ai/questions.py); the rules here have the last word:
a monitor must be authenticated and from a sender you know, trust comes from history
and the scam checks, a suspicious message never gets a line in the model's words, and
entity keys are anchored to the sender's domain.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import and_, exists, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ailabox import policy
from ailabox.ai.classify import (
    _llm,
    _sender,
    _sender_view,
    clean_digest,
    needs_you,
)
from ailabox.ai.providers import LLM, AIError
from ailabox.ai.questions import (
    CATALOGUE_VERSION,
    DAY_KINDS,
    EVENT_STATES,
    NEW,
    NONE,
    URGENCIES,
)
from ailabox.ai.questions import sender_domain as entity_domain
from ailabox.config import Settings
from ailabox.db.models import (
    Account,
    Mailbox,
    Message,
    MessageRecord,
    MessageRisk,
    MessageText,
    utcnow,
)
from ailabox.risk import history, learned, scorer

log = logging.getLogger(__name__)

BATCH = 20
MAX_PAYLOAD = 160
MAX_ASKS = 5


# Every field a record has besides its keys, empty: each record sets all of them, so a
# new one (spam after being classified, say) leaves nothing of the old one behind.
EMPTY: dict[str, Any] = {
    "status": "unread", "kind": None, "proposed_kind": None, "trust": None,
    "needs_you": False, "urgency": None, "deadline": None, "entity_key": None,
    "entity_label": None, "entity_type": None, "payload": None, "event_state": None,
    "resolves": None, "reading": None, "asks": [], "turn": None, "confidence": None,
    "judge": None, "model": None, "notes": None,
}  # fmt: skip


@dataclass
class Context:
    """What the rules need to know about one account, gathered once per batch."""

    account_id: uuid.UUID
    mine: set[str]  # your own addresses
    junk: set[str]  # junk mailbox ids
    sent: set[str]  # Sent mailbox ids
    known_domains: frozenset[str]
    may_read: bool  # a model is set up, and you let it read your mail
    threshold: float
    embed_model: str | None
    junk_probability: dict[uuid.UUID, float] = field(default_factory=dict)


async def context(
    db: AsyncSession,
    settings: Settings,
    account_id: uuid.UUID,
    messages: list[Message],
    embed_model: str | None,
) -> Context:
    account = await db.get(Account, account_id)
    boxes = (
        await db.execute(
            select(Mailbox.role, Mailbox.jmap_id).where(
                Mailbox.account_id == account_id, Mailbox.role.in_(["junk", "sent"])
            )
        )
    ).all()
    sent = {j for r, j in boxes if r == "sent"}
    mine = {(account.email_address or "").lower()} if account else set()
    if sent:
        mine |= set(
            await db.scalars(
                select(Message.sender_email)
                .where(Message.account_id == account_id, Message.mailbox_ids.overlap(list(sent)))
                .distinct()
                .limit(50)
            )
        )
    known = await history.known_domains(db, account_id)
    return Context(
        account_id=account_id,
        mine=mine - {""},
        junk={j for r, j in boxes if r == "junk"},
        sent=sent,
        known_domains=known.domains,
        may_read=await policy.may_use_llm(db, account_id, settings),
        threshold=settings.ai.record_confidence,
        embed_model=embed_model,
        junk_probability=await learned.junk_probability(
            db, account_id, [m.id for m in messages], embed_model
        ),
    )


def _one_of(value: object, allowed: list[str]) -> str | None:
    v = str(value or "").strip().lower()
    return v if v in allowed else None


def _deadline(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        return None


_SLUG = re.compile(r"[^a-z0-9/._-]+")


MAX_SLUG = 60


def entity_key(
    choice: object, label: object, domain: str, known: dict[str, str | None]
) -> tuple[str | None, str | None, str]:
    """(key, label, note). A listed key keeps the label it already has, so one thing
    keeps one name; 'none' is no entity; anything else is a new key under the domain."""
    # Keys have no spaces; the model sometimes copies the "(type)" after one.
    words = str(choice or "").split()
    picked = words[0] if words else ""
    if picked == NONE:
        return None, None, ""
    if picked and picked != NEW and picked in known:
        return picked, known[picked], ""
    name = clean_digest(label)[:200] or None
    slug = _SLUG.sub("-", str(label or "").strip().lower()).strip("-")[:MAX_SLUG].strip("-")
    if not slug or not domain:
        return None, None, ""
    # A key-shaped choice that isn't listed is worth a note; a label put in its place isn't.
    key_shaped = re.fullmatch(r"[a-z0-9.-]+\.[a-z]+:\S+", picked) is not None
    note = f"the model chose {picked!r}, which isn't listed; " if key_shaped else ""
    return f"{domain}:{slug}", name, note


def _reading(value: object) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    out: dict[str, Any] = {}
    for k in ("value", "delta_pct"):
        v = value.get(k)
        out[k] = float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None
    for k in ("unit", "window"):
        out[k] = clean_digest(value.get(k))[:40]
    raw = value.get("items")
    items: list[Any] = raw if isinstance(raw, list) else []
    out["items"] = [clean_digest(i)[:120] for i in items[:20]]
    if out["value"] is None and not out["items"]:
        return None
    return out


async def _replies_to_you(db: AsyncSession, ctx: Context, message: Message) -> bool:
    """It replies to something you sent, or you've written to this address before."""
    sender = _sender(message)
    refs = [r.lower() for r in [*(message.in_reply_to or []), *(message.references or [])]][:50]
    if not ctx.sent:
        return False
    in_sent = Message.mailbox_ids.overlap(list(ctx.sent))
    conditions: list[Any] = []
    if refs:
        conditions.append(func.lower(Message.message_id_header).in_(refs))
    if sender:
        conditions.append(
            text(
                'EXISTS (SELECT 1 FROM jsonb_array_elements(message."to" || message.cc '
                "|| message.bcc) r WHERE lower(r->>'email') = :sender)"
            ).bindparams(sender=sender)
        )
    if not conditions:
        return False
    found = await db.scalar(
        select(
            exists().where(and_(Message.account_id == ctx.account_id, in_sent, or_(*conditions)))
        )
    )
    return bool(found)


async def build(
    db: AsyncSession,
    ctx: Context,
    message: Message,
    risk: MessageRisk | None,
    answer: dict[str, Any] | None,
    model: str | None = None,
) -> dict[str, Any]:
    """The record's values. ``answer`` is the model's (``model`` names it), or None if it
    didn't read it."""
    values: dict[str, Any] = {
        **EMPTY,
        "message_id": message.id,
        "account_id": message.account_id,
        "received_at": message.received_at,
        "catalogue_version": CATALOGUE_VERSION,
        "updated_at": utcnow(),
    }
    sender = _sender(message)
    category, decision = await _sender_view(db, ctx.account_id, sender)
    level = risk.level if risk else None
    in_junk = bool(set(message.mailbox_ids) & ctx.junk) or "$junk" in (message.keywords or [])
    # Mail from a trusted network is yours even if it looks like junk (the scam checks move
    # it out of Junk); only your putting it back in Junk makes it spam.
    internal = bool(risk and risk.trusted_source == "network")
    junk = in_junk or (
        not internal
        and (
            decision == "spam"
            or category == "spam"
            or ctx.junk_probability.get(message.id, 0.0) >= learned.JUNK_AT
        )
    )
    if level == "scam":
        return {**values, "status": "scam"}
    if junk:
        return {**values, "status": "spam"}
    if sender in ctx.mine and level in (None, "ok"):
        return {**values, "status": "self"}
    if not answer:
        reason = "no model may read it" if not ctx.may_read else "the model didn't answer"
        return {**values, "status": "unread", "notes": reason}

    authenticated = bool(risk and risk.authenticated)
    # A trusted network or domain (Administration → Mail server) is your own system:
    # authenticated, and known even if you've never written to it.
    own_system = bool(risk and risk.trusted_source)
    domain = entity_domain(sender)
    notes: list[str] = []
    if own_system and risk:
        notes.append(f"from your own systems (trusted {risk.trusted_source})")
    kind = _one_of(answer.get("day_kind"), DAY_KINDS)
    try:
        confidence = float(answer.get("kind_confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    if kind == "monitor" and not (authenticated and (own_system or domain in ctx.known_domains)):
        kind = "account"
        notes.append(
            "not a monitor: "
            + ("the sender isn't authenticated" if not authenticated else "an unknown sender")
        )
    reply, action = needs_you(answer, sender, category, decision, level)
    promotional = kind == "promotional"
    if promotional:  # marketing never needs you, and its "ends Sunday" is no deadline
        reply = action = False
    known_keys: dict[str, str | None] = {
        k: label for k, label in (
            await db.execute(
                select(MessageRecord.entity_key, func.max(MessageRecord.entity_label))
                .where(
                    MessageRecord.account_id == ctx.account_id,
                    MessageRecord.entity_key.like(f"{domain}:%"),
                )
                .group_by(MessageRecord.entity_key)
            )
        ).all() if k
    }  # fmt: skip
    raw_entity = answer.get("entity")
    entity: dict[str, Any] = raw_entity if isinstance(raw_entity, dict) else {}
    if promotional:
        # Marketing is grouped by who sent it, not by what it's about.
        key, label, note = None, None, ""
    else:
        key, label, note = entity_key(entity.get("choice"), entity.get("label"), domain, known_keys)
    if note:
        notes.append(note.rstrip("; "))
    if key and not authenticated:
        notes.append("entity under an unverified domain")
    if level == "suspicious":
        trust = "suspicious"
    elif kind == "conversation":
        trust = "trusted" if await _replies_to_you(db, ctx, message) else "unknown"
    else:
        trust = "trusted" if authenticated else "unknown"
    if trust == "suspicious":
        name = (message.from_[0].get("name") if message.from_ else "") or sender
        payload = f"Suspicious: claims to be from {name}"[:MAX_PAYLOAD]
    else:
        # The subject stands in when the model gives no line (it sometimes doesn't, for
        # newsletter articles).
        payload = clean_digest(answer.get("payload") or message.subject)[:MAX_PAYLOAD]
    event_state = _one_of(answer.get("event_state"), EVENT_STATES)
    event_state = None if event_state == "none" else event_state
    # Something wrong that a sender you can verify reports needs you, whatever the model
    # said about acting on it. Unverified mail can't put itself on your list this way.
    if event_state == "firing" and kind in ("monitor", "account") and trust == "trusted":
        action = True
    resolves = str(answer.get("resolves") or "").strip()
    raw_asks = answer.get("asks")
    asks: list[Any] = raw_asks if isinstance(raw_asks, list) else []
    status = "classified" if kind and confidence >= ctx.threshold else "unclassified"
    return {
        **values,
        "status": status,
        "kind": kind if status == "classified" else None,
        "proposed_kind": kind,
        "trust": trust,
        "needs_you": bool(reply or action),
        "urgency": _one_of(answer.get("urgency"), URGENCIES),
        "deadline": None if promotional else _deadline(answer.get("deadline")),
        "entity_key": key,
        "entity_label": label,
        "entity_type": (clean_digest(entity.get("type"))[:40] or None) if key else None,
        "payload": payload or None,
        "event_state": event_state,
        "resolves": resolves[:200] if resolves in known_keys else None,
        "reading": _reading(answer.get("reading")),
        "asks": [clean_digest(a)[:200] for a in asks[:MAX_ASKS] if str(a).strip()]
        if kind == "conversation" and trust != "suspicious"
        else [],
        "confidence": round(confidence, 3),
        "judge": "llm",
        "model": (model or "")[:120] or None,
        "notes": "; ".join(notes) or None,
    }


_QUEUE = text(
    """
    UPDATE message m SET record_pending = true
    WHERE m.received_at > now() - make_interval(days => :days)
      AND NOT m.is_draft AND NOT m.record_pending
      AND NOT (cardinality(m.mailbox_ids) > 0 AND m.mailbox_ids <@ ARRAY(
            SELECT b.jmap_id FROM mailbox b
            WHERE b.account_id = m.account_id AND b.role IN ('sent', 'drafts')))
      AND (:everything OR NOT EXISTS (
            SELECT 1 FROM message_record r
            WHERE r.message_id = m.id AND r.catalogue_version >= :version))
    """
)


async def queue(db: AsyncSession, days: int, everything: bool = False) -> int:
    """Have the record step (re)make records for mail received in the last ``days``:
    those without one or made with older questions, or all of them. Doesn't commit."""
    result = await db.execute(
        _QUEUE, {"days": days, "everything": everything, "version": CATALOGUE_VERSION}
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def store(db: AsyncSession, values: dict[str, Any]) -> None:
    """Write a record, replacing any earlier one. Doesn't commit."""
    stmt = insert(MessageRecord).values(**values)
    update = {k: stmt.excluded[k] for k in values if k != "message_id"}
    await db.execute(stmt.on_conflict_do_update(index_elements=["message_id"], set_=update))


async def run_step(
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    llm: LLM | None,
    account_id: uuid.UUID,
    embed_model: str | None,
) -> int:
    """Records for mail the classifier doesn't see (filed elsewhere, the backfill).

    Newest first, after new mail. Pauses while the model is unavailable.
    """
    async with sessionmaker() as db:
        batch = list(
            await db.scalars(
                select(Message)
                .where(
                    Message.account_id == account_id,
                    Message.record_pending.is_(True),
                    Message.ai_pending.is_(False),
                    Message.rules_pending.is_(False),
                    Message.risk_pending.is_(False),
                )
                .order_by(Message.received_at.desc())
                .limit(BATCH)
            )
        )
        if not batch:
            return 0
        ctx = await context(db, settings, account_id, batch, embed_model)
        done = 0
        for message in batch:
            risk = await db.get(MessageRisk, message.id)
            values = await build(db, ctx, message, risk, None)
            if values["status"] == "unread" and ctx.may_read and llm is not None:
                body = await db.scalar(
                    select(MessageText.text).where(MessageText.message_id == message.id)
                )
                try:
                    answer = await _llm(
                        db, llm, message, body or message.preview, [], False,
                        scorer.evidence(risk),
                    )  # fmt: skip
                except AIError as e:
                    if e.retryable:
                        log.info("Language model unavailable (%s); records wait for it", e)
                        break
                    log.warning("Record for %s: the model failed: %s", message.id, e)
                    answer = {}
                values = await build(db, ctx, message, risk, answer, llm.model)
            await store(db, values)
            message.record_pending = False
            done += 1
        await db.commit()
        return done


# --- checking: ailabox day-report --------------------------------------------------------

_RECEIVED_SQL = text(
    """
    SELECT m.id, m.subject, m."from"->0->>'email' AS sender, m.received_at,
           r.message_id IS NOT NULL AS has_record, m.record_pending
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


def footer(counts: dict[str, int], total: int) -> str:
    """The day card's footer: counted from records, never from model output."""
    parts = [f"{total} messages"]
    for status, word in (("scam", "likely scam"), ("spam", "spam"),
                         ("unclassified", "unclassified"), ("unread", "not read by a model"),
                         ("missing", "without a record")):  # fmt: skip
        if counts.get(status):
            plural = "s" if status == "scam" and counts[status] > 1 else ""
            parts.append(f"{counts[status]} {word}{plural}")
    return " · ".join(parts) if len(parts) > 1 else f"{total} messages · all accounted for"


async def report(
    db: AsyncSession, account_id: uuid.UUID, day: date, tz: str | None, echo: Any
) -> dict[str, int]:
    """Print one day's records, grouped as a day card would be, and its footer."""
    from datetime import datetime, time, timedelta
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        zone = ZoneInfo(tz or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
    start = datetime.combine(day, time.min, tzinfo=zone)
    end = start + timedelta(days=1)
    received = (
        (await db.execute(_RECEIVED_SQL, {"a": account_id, "start": start, "end": end}))
        .mappings()
        .all()
    )
    records = {
        r.message_id: r
        for r in await db.scalars(
            select(MessageRecord).where(MessageRecord.message_id.in_([m["id"] for m in received]))
        )
    }
    counts: dict[str, int] = {}
    groups: dict[str, list[str]] = {}
    for m in received:
        r = records.get(m["id"])
        if r is None:
            counts["missing"] = counts.get("missing", 0) + 1
            pending = " (queued)" if m["record_pending"] else ""
            groups.setdefault("WITHOUT A RECORD", []).append(f"{m['subject'][:60]}{pending}")
            continue
        counts[r.status] = counts.get(r.status, 0) + 1
        if r.status != "classified":
            if r.status in ("unclassified", "unread", "self"):
                why = f" [{r.proposed_kind}?]" if r.proposed_kind else ""
                groups.setdefault(r.status.upper(), []).append(f"{m['subject'][:60]}{why}")
            continue
        heading = "NEEDS YOU" if r.needs_you or r.urgency in ("high", "critical") else (
            (r.kind or "").upper()
        )  # fmt: skip
        extras = [x for x in (
            r.urgency if r.urgency not in (None, "normal", "low") else None,
            f"deadline {r.deadline:%m/%d}" if r.deadline else None,
            r.event_state, f"trust {r.trust}" if r.trust != "trusted" else None,
        ) if x]  # fmt: skip
        entity = f"{r.entity_label}: " if r.entity_label else ""
        groups.setdefault(heading, []).append(
            f"{entity}{r.payload or m['subject'][:60]}"
            + (f"  [{', '.join(extras)}]" if extras else "")
            + (f"  <{r.entity_key}>" if r.entity_key else "")
        )
    echo(f"{day:%A %Y-%m-%d} ({zone.key})")
    order = ["NEEDS YOU", "MONITOR", "ACCOUNT", "CONVERSATION", "PROMOTIONAL", "SELF",
             "UNCLASSIFIED", "UNREAD", "WITHOUT A RECORD"]  # fmt: skip
    for heading in order:
        for i, line in enumerate(groups.get(heading, [])):
            if i == 0:
                echo(f" {heading}")
            echo(f"   {line}")
    echo(f" ─ {footer(counts, len(received))}")
    return counts
