"""Is mail flowing? For Administration → Mail server and the admin's warning banner.

Three things, each of which fails quietly otherwise:

- Mail arriving: the newest mail Stalwart holds, asked of Stalwart itself, so a relay or
  network in front that stops passing mail on shows up as silence here.
- Ailabox keeping up: the newest mail Ailabox has synced, against Stalwart's.
- The AI models answering, and how much work waits for them (search indexing, scam
  checks, classification, Day View records). Work waits while a model is unreachable and
  catches up afterwards, so a growing queue is the sign.

Counts and dates only: nothing from the mail itself.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox.config import Settings
from ailabox.db.models import Account, InstanceSetting, Mailbox
from ailabox.jmap.client import JmapClient

# Mail Stalwart has but Ailabox hasn't synced, older than this, means sync is behind.
SYNC_GRACE = timedelta(minutes=10)
PROBE_TIMEOUT = 5.0


@dataclass
class AccountMail:
    account_id: uuid.UUID
    name: str
    newest_received: datetime | None  # in Stalwart
    newest_synced: datetime | None  # in Ailabox
    error: str | None = None


@dataclass
class Service:
    role: str  # embedding | language
    provider: str
    model: str
    host: str
    reachable: bool | None  # None: not checked (a cloud service)
    message: str


@dataclass
class Queue:
    key: str
    label: str
    waiting: int
    oldest: datetime | None


@dataclass
class Health:
    checked_at: datetime
    quiet_hours: int = 12  # warn after this long without mail; 0: never
    accounts: list[AccountMail] = field(default_factory=list)
    services: list[Service] = field(default_factory=list)
    queues: list[Queue] = field(default_factory=list)

    @property
    def newest_received(self) -> datetime | None:
        dates = [a.newest_received for a in self.accounts if a.newest_received]
        return max(dates) if dates else None


def _ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


async def _stalwart_newest(jmap: JmapClient, jmap_account: str, skip: list[str]) -> datetime | None:
    """The newest mail received in the account, leaving out Sent and Drafts."""
    args: dict[str, object] = {
        "accountId": jmap_account,
        "sort": [{"property": "receivedAt", "isAscending": False}],
        "limit": 1,
    }
    if skip:
        args["filter"] = {"inMailboxOtherThan": skip}
    found = await jmap.call("Email/query", args)
    if not found.get("ids"):
        return None
    got = await jmap.call(
        "Email/get",
        {"accountId": jmap_account, "ids": found["ids"][:1], "properties": ["receivedAt"]},
    )
    items = got.get("list") or []
    return _ts(items[0].get("receivedAt")) if items else None


_SYNCED = text(
    """
    SELECT max(received_at) FROM message m
    WHERE m.account_id = :a AND NOT m.is_draft
      AND NOT (cardinality(m.mailbox_ids) > 0 AND m.mailbox_ids <@ CAST(:skip AS varchar[]))
    """
)

# The same conditions the worker uses to pick its next batch. Embedding only has work for
# messages with text (ailabox/search/indexer.py joins message_text).
_QUEUES = text(
    """
    WITH m AS (
      SELECT message.*, (t.message_id IS NOT NULL) AS has_text
      FROM message LEFT JOIN message_text t ON t.message_id = message.id
      WHERE message.account_id = :a
    )
    SELECT
      count(*) FILTER (WHERE text_indexed_at IS NULL),
      min(received_at) FILTER (WHERE text_indexed_at IS NULL),
      count(*) FILTER (WHERE :model <> '' AND text_indexed_at IS NOT NULL AND has_text
                         AND embedded_model IS DISTINCT FROM :model),
      min(received_at) FILTER (WHERE :model <> '' AND text_indexed_at IS NOT NULL AND has_text
                         AND embedded_model IS DISTINCT FROM :model),
      count(*) FILTER (WHERE risk_pending),
      min(received_at) FILTER (WHERE risk_pending),
      count(*) FILTER (WHERE ai_pending),
      min(received_at) FILTER (WHERE ai_pending),
      count(*) FILTER (WHERE record_pending),
      min(received_at) FILTER (WHERE record_pending)
    FROM m
    """
)

QUEUE_LABELS = [
    ("text", "Search index (words)"),
    ("embedding", "Search index (meaning)"),
    ("risk", "Scam checks"),
    ("classify", "Classification"),
    ("records", "Day View records"),
]


async def _accounts(db: AsyncSession, jmap: JmapClient) -> list[AccountMail]:
    out = []
    accounts = (
        await db.execute(
            select(Account.id, Account.name, Account.jmap_account_id).order_by(Account.name)
        )
    ).all()
    for account_id, name, jmap_account in accounts:
        skip = list(
            await db.scalars(
                select(Mailbox.jmap_id).where(
                    Mailbox.account_id == account_id, Mailbox.role.in_(("sent", "drafts"))
                )
            )
        )
        synced = await db.scalar(_SYNCED, {"a": account_id, "skip": skip})
        row = AccountMail(account_id, name, None, synced)
        if jmap_account:
            try:
                row.newest_received = await _stalwart_newest(jmap, jmap_account, skip)
            except Exception as e:  # Stalwart down or the account gone: say so, go on
                row.error = f"Stalwart didn't answer ({e.__class__.__name__})."
        out.append(row)
    return out


async def _queues(db: AsyncSession, accounts: list[AccountMail], model: str) -> list[Queue]:
    queues = [Queue(key, label, 0, None) for key, label in QUEUE_LABELS]
    for a in accounts:
        row = (await db.execute(_QUEUES, {"a": a.account_id, "model": model})).one()
        for i, q in enumerate(queues):
            n, oldest = row[2 * i], row[2 * i + 1]
            q.waiting += int(n or 0)
            if oldest and (q.oldest is None or oldest < q.oldest):
                q.oldest = oldest
    return [q for q in queues if q.key != "embedding" or model]


def _host(url: str) -> str:
    """host:port only: never a user name or key someone put in the URL."""
    p = urlparse(url)
    return f"{p.hostname}:{p.port}" if p.port else (p.hostname or url)


async def _probe(url: str) -> tuple[bool, str]:
    """Any HTTP answer means the server is there; no connection means it isn't."""
    try:
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT) as http:
            r = await http.get(url)
    except httpx.TimeoutException:
        return False, f"{_host(url)} didn't answer within {PROBE_TIMEOUT:.0f} seconds."
    except httpx.HTTPError as e:
        return False, f"Can't connect to {_host(url)} ({e.__class__.__name__})."
    return True, f"{_host(url)} answers (HTTP {r.status_code})."


async def _services(settings: Settings) -> list[Service]:
    ai = settings.ai
    out = []
    targets: list[tuple[str, str, str, str]] = []  # role, provider, model, url
    if ai.embedding_provider == "ollama":
        targets.append(("embedding", "ollama", ai.embedding_model, ai.ollama_url))
    elif ai.embedding_provider == "openai_compatible":
        targets.append(
            ("embedding", "openai_compatible", ai.embedding_model, ai.embedding_endpoint()[0])
        )
    if ai.llm_provider == "ollama":
        targets.append(("language", "ollama", ai.llm_model, ai.ollama_url))
    elif ai.llm_provider == "openai_compatible":
        targets.append(("language", "openai_compatible", ai.llm_model, ai.openai_compatible_url))
    elif ai.llm_provider == "anthropic":
        out.append(
            Service("language", "anthropic", ai.llm_model, "api.anthropic.com", None,
                    "A cloud service: not checked from here.")
        )  # fmt: skip
    for role, provider, model, url in targets:
        ok, message = await _probe(url)
        out.append(Service(role, provider, model, _host(url), ok, message))
    return sorted(out, key=lambda s: s.role)


# --- how long is too quiet -------------------------------------------------------------
# Set in Administration → Mail server and stored here; stalwart.quiet_hours in the
# configuration file is the starting point until then.

QUIET_KEY = "mail_flow"


async def saved_quiet_hours(db: AsyncSession) -> int | None:
    row = await db.get(InstanceSetting, QUIET_KEY)
    value = row.value.get("quiet_hours") if row else None
    return value if isinstance(value, int) and value >= 0 else None


async def quiet_hours(db: AsyncSession, settings: Settings) -> int:
    saved = await saved_quiet_hours(db)
    return settings.stalwart.quiet_hours if saved is None else saved


async def save_quiet_hours(db: AsyncSession, hours: int | None) -> None:
    """Save the setting; None forgets it, so the configuration file's value applies."""
    row = await db.get(InstanceSetting, QUIET_KEY)
    if hours is None:
        if row is not None:
            await db.delete(row)
    elif row is None:
        db.add(InstanceSetting(key=QUIET_KEY, value={"quiet_hours": hours}))
    else:
        row.value = {**row.value, "quiet_hours": hours}
    await db.commit()
    forget()


async def check(db: AsyncSession, jmap: JmapClient, settings: Settings) -> Health:
    h = Health(checked_at=datetime.now(UTC), quiet_hours=await quiet_hours(db, settings))
    h.accounts = await _accounts(db, jmap)
    model = settings.ai.embedding_model if settings.ai.embedding_provider != "none" else ""
    h.queues = await _queues(db, h.accounts, model)
    h.services = await _services(settings)
    return h


def problems(h: Health) -> list[tuple[str, str]]:
    """(code, message) for what needs an administrator."""
    found: list[tuple[str, str]] = []
    quiet = h.quiet_hours
    newest = h.newest_received
    if quiet and newest and h.checked_at - newest > timedelta(hours=quiet):
        hours = int((h.checked_at - newest).total_seconds() // 3600)
        found.append(
            (
                "no_mail",
                f"No mail has arrived for {hours} hours (the newest is from "
                f"{newest:%Y-%m-%d %H:%M} UTC). If you expect more, check what's in front of "
                "the mail server: a relay or tunnel, port forwarding, DNS (MX records).",
            )
        )
    for a in h.accounts:
        if (
            a.newest_received
            and h.checked_at - a.newest_received > SYNC_GRACE
            and (a.newest_synced is None or a.newest_received - a.newest_synced > SYNC_GRACE)
        ):
            found.append(
                (
                    "sync_behind",
                    f"Ailabox is behind for {a.name}: Stalwart has mail from "
                    f"{a.newest_received:%Y-%m-%d %H:%M} UTC that Ailabox hasn't synced. "
                    "Check that the worker is running (docker compose ps).",
                )
            )
    # One warning per unreachable server, even when it runs both models.
    waiting = {q.key: q.waiting for q in h.queues}
    down: dict[str, list[Service]] = {}
    for s in h.services:
        if s.reachable is False:
            down.setdefault(s.host, []).append(s)
    for services in down.values():
        names, jobs, backlog = [], [], 0
        for s in services:
            names.append(f"{s.role} model ({s.model or s.provider})")
            if s.role == "embedding":
                jobs.append("search by meaning")
                backlog += waiting.get("embedding", 0)
            else:
                jobs += ["classification", "Day View records", "the Today briefing"]
                backlog += waiting.get("classify", 0) + waiting.get("records", 0)
        which = " and the ".join(names)
        found.append(
            (
                "ai_unreachable",
                f"The {which} can't be reached: {services[0].message} Ailabox keeps the "
                f"work for {', '.join(jobs)} and catches up when it answers."
                + (f" {backlog} waiting." if backlog else ""),
            )
        )
    return found


# The banner checks often; this runs at most once a minute per process.
_cache: tuple[float, Health] | None = None
_CACHE_SECONDS = 60.0


async def cached(db: AsyncSession, jmap: JmapClient, settings: Settings) -> Health:
    global _cache
    now = time.monotonic()
    if _cache is None or now - _cache[0] > _CACHE_SECONDS:
        _cache = (now, await check(db, jmap, settings))
    return _cache[1]


def forget() -> None:
    global _cache
    _cache = None
