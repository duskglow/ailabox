"""Administration → Mail server: problems, connection tests, bans, relay trust and logs.

Administrators only. Everything here is Stalwart's own state (see ailabox/stalwart.py),
except the logs, which are Stalwart's log files shared with Ailabox (ailabox/mail/
serverlog.py), the connection tests (ailabox/mail/porttest.py), and the networks and
domains of your own systems (ailabox/risk/sources.py).
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from ailabox import stalwart
from ailabox.api.v1.domains import _stalwart_error
from ailabox.api.v1.mail import Jmap
from ailabox.auth.sessions import DB, AdminPrincipal, AppSettings
from ailabox.jmap.client import JmapError
from ailabox.mail import health, server, serverlog
from ailabox.risk import sources

log = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/mailserver", tags=["mail server"])

RESTART_HINT = (
    "Stalwart opens and changes ports only when it starts: restart it (docker compose "
    "restart stalwart) for this to take effect."
)


def _network(value: str) -> str:
    """An address or network in canonical form, or 422."""
    try:
        return (
            str(ipaddress.ip_network(value.strip(), strict=False))
            .removesuffix("/32")
            .removesuffix("/128")
        )
    except ValueError as e:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"“{value.strip()[:60]}” isn't an IP address or network (like 203.0.113.0/24).",
        ) from e


def _expiry(hours: int | None) -> str | None:
    if not hours:
        return None
    return (datetime.now(UTC) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- status -------------------------------------------------------------------------------


class ProblemOut(BaseModel):
    code: Literal[
        "blocked_internal",
        "relayed_without_proxy",
        "proxy_error",
        "no_submission",
        "no_logs",
        "no_mail",
        "sync_behind",
        "ai_unreachable",
    ]
    message: str
    address: str | None
    ids: list[str] = Field(description="Blocked entries that Unblock removes.")
    listener_id: str | None
    port: int | None


class StatusOut(BaseModel):
    problems: list[ProblemOut]


@router.get("/status", response_model=StatusOut)
async def mail_server_status(
    principal: AdminPrincipal, db: DB, jmap: Jmap, settings: AppSettings, fresh: bool = False
) -> StatusOut:
    """What's wrong with the mail server, if anything: Stalwart's setup, and whether mail
    is arriving, syncing and being processed. Checked at most once a minute unless fresh
    is set."""
    try:
        if fresh:
            server.forget_problems()
            health.forget()
        found = await server.cached_problems(jmap, settings)
    except JmapError as e:
        raise _stalwart_error(e) from e
    out = [ProblemOut.model_validate(p, from_attributes=True) for p in found]
    try:
        h = await health.cached(db, jmap, settings)
    except Exception:
        log.exception("Checking mail flow failed")
    else:
        out += [
            ProblemOut(
                code=code, message=message, address=None, ids=[], listener_id=None, port=None
            )
            for code, message in health.problems(h)
        ]
    return StatusOut(problems=out)


# --- mail flow ------------------------------------------------------------------------------


class AccountMailOut(BaseModel):
    name: str
    newest_received: datetime | None = Field(description="The newest mail Stalwart holds.")
    newest_synced: datetime | None = Field(description="The newest mail Ailabox has synced.")
    error: str | None


class ServiceOut(BaseModel):
    role: Literal["embedding", "language"]
    provider: str
    model: str
    host: str
    reachable: bool | None = Field(description="Null: not checked (a cloud service).")
    message: str


class QueueOut(BaseModel):
    key: str
    label: str
    waiting: int
    oldest: datetime | None = Field(description="When the oldest waiting message arrived.")


class HealthOut(BaseModel):
    checked_at: datetime
    quiet_hours: int = Field(description="Warn after this many hours without mail; 0: never.")
    quiet_hours_saved: bool = Field(
        description="Set in the app; otherwise the configuration file's value applies."
    )
    accounts: list[AccountMailOut]
    services: list[ServiceOut]
    queues: list[QueueOut]


async def _health_out(db: DB, jmap: Jmap, settings: AppSettings) -> HealthOut:
    h = await health.cached(db, jmap, settings)
    return HealthOut(
        checked_at=h.checked_at,
        quiet_hours=h.quiet_hours,
        quiet_hours_saved=await health.saved_quiet_hours(db) is not None,
        accounts=[AccountMailOut.model_validate(a, from_attributes=True) for a in h.accounts],
        services=[ServiceOut.model_validate(s, from_attributes=True) for s in h.services],
        queues=[QueueOut.model_validate(q, from_attributes=True) for q in h.queues],
    )


@router.get("/health", response_model=HealthOut)
async def mail_flow_health(
    principal: AdminPrincipal, db: DB, jmap: Jmap, settings: AppSettings, fresh: bool = False
) -> HealthOut:
    """Whether mail is arriving, Ailabox keeps up, and the AI models answer. Counts and
    dates only. Checked at most once a minute unless fresh is set."""
    if fresh:
        health.forget()
    return await _health_out(db, jmap, settings)


class QuietHoursIn(BaseModel):
    hours: int | None = Field(
        ge=0,
        le=24 * 30,
        description="Warn after this many hours without mail; 0: never. Null goes back "
        "to the configuration file's value (stalwart.quiet_hours).",
    )


@router.put("/quiet-hours", response_model=HealthOut)
async def set_quiet_hours(
    body: QuietHoursIn, principal: AdminPrincipal, db: DB, jmap: Jmap, settings: AppSettings
) -> HealthOut:
    """How long without mail before administrators are warned."""
    await health.save_quiet_hours(db, body.hours)
    return await _health_out(db, jmap, settings)


# --- connection tests ---------------------------------------------------------------------


class TestIn(BaseModel):
    port: int | None = Field(None, description="Test one port; all mail ports if empty.")


class TestResultOut(BaseModel):
    port: int
    name: str
    where: Literal["inside", "outside"]
    host: str
    ok: bool
    message: str
    seen_as: str | None = Field(description="The address Stalwart logged for the connection.")
    elapsed_ms: int
    cert_names: list[str]
    cert_expires: str | None


class TestOut(BaseModel):
    public_host: str
    results: list[TestResultOut]


@router.post("/test", response_model=TestOut)
async def test_connections(
    body: TestIn, principal: AdminPrincipal, jmap: Jmap, settings: AppSettings
) -> TestOut:
    """Connect to each mail port, from inside and through the public host name: greet,
    switch to TLS, hang up. Never signs in or sends mail."""
    try:
        host, results = await server.run_tests(jmap, settings, body.port)
    except JmapError as e:
        raise _stalwart_error(e) from e
    return TestOut(
        public_host=host,
        results=[TestResultOut.model_validate(r, from_attributes=True) for r in results],
    )


# --- blocked and allowed addresses ------------------------------------------------------


class IpEntryOut(BaseModel):
    id: str
    address: str
    reason: str | None = Field(
        description="Why: authFailure, rcptToFailure, loitering, portScanning, manual, or "
        "a note for allowed addresses."
    )
    created_at: str | None
    expires_at: str | None
    internal: bool = Field(description="A private, loopback or shared address.")


class IpIn(BaseModel):
    address: str = Field(max_length=64, description="An address or a network.")
    hours: int | None = Field(None, ge=1, le=24 * 365, description="Expires after; never if empty.")
    note: str | None = Field(None, max_length=200)


class IdsIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)


def _entries(items: list[stalwart.IpEntry]) -> list[IpEntryOut]:
    from ailabox.mail.porttest import is_internal

    return [
        IpEntryOut(
            id=i.id, address=i.address, reason=i.reason, created_at=i.created_at,
            expires_at=i.expires_at, internal=is_internal(i.address),
        )
        for i in sorted(items, key=lambda x: x.created_at or "", reverse=True)
    ]  # fmt: skip


@router.get("/blocked", response_model=list[IpEntryOut])
async def blocked_addresses(principal: AdminPrincipal, jmap: Jmap) -> list[IpEntryOut]:
    """Addresses Stalwart refuses: banned automatically, or blocked by hand."""
    try:
        return _entries(await stalwart.list_blocked(jmap))
    except JmapError as e:
        raise _stalwart_error(e) from e


@router.post("/blocked", response_model=list[IpEntryOut])
async def block_address(body: IpIn, principal: AdminPrincipal, jmap: Jmap) -> list[IpEntryOut]:
    """Refuse every connection from an address or network."""
    address = _network(body.address)
    try:
        await stalwart.block(jmap, address, _expiry(body.hours))
        server.forget_problems()
        return _entries(await stalwart.list_blocked(jmap))
    except JmapError as e:
        raise _stalwart_error(e) from e


@router.post("/blocked/remove", response_model=list[IpEntryOut])
async def unblock_addresses(body: IdsIn, principal: AdminPrincipal, jmap: Jmap) -> list[IpEntryOut]:
    """Lift blocks. An address banned automatically is banned again if it misbehaves again."""
    try:
        await stalwart.unblock(jmap, body.ids)
        server.forget_problems()
        return _entries(await stalwart.list_blocked(jmap))
    except JmapError as e:
        raise _stalwart_error(e) from e


@router.get("/allowed", response_model=list[IpEntryOut])
async def allowed_addresses(principal: AdminPrincipal, jmap: Jmap) -> list[IpEntryOut]:
    """Addresses Stalwart never bans."""
    try:
        return _entries(await stalwart.list_allowed(jmap))
    except JmapError as e:
        raise _stalwart_error(e) from e


@router.post("/allowed", response_model=list[IpEntryOut])
async def allow_address(body: IpIn, principal: AdminPrincipal, jmap: Jmap) -> list[IpEntryOut]:
    """Never ban an address or network. Failed sign-ins from it are then never stopped:
    use it for your own networks, not for a relay (trust the relay instead)."""
    address = _network(body.address)
    try:
        await stalwart.allow(jmap, address, body.note, _expiry(body.hours))
        return _entries(await stalwart.list_allowed(jmap))
    except JmapError as e:
        raise _stalwart_error(e) from e


@router.post("/allowed/remove", response_model=list[IpEntryOut])
async def disallow_addresses(
    body: IdsIn, principal: AdminPrincipal, jmap: Jmap
) -> list[IpEntryOut]:
    try:
        await stalwart.disallow(jmap, body.ids)
        return _entries(await stalwart.list_allowed(jmap))
    except JmapError as e:
        raise _stalwart_error(e) from e


# --- ban rules ----------------------------------------------------------------------------


class BanRule(BaseModel):
    count: int | None = Field(None, ge=1, le=1_000_000, description="Events before a ban; "
                              "never bans if empty.")  # fmt: skip
    per_ms: int | None = Field(None, ge=1000, description="Counted over this long (ms).")
    ban_ms: int | None = Field(None, ge=60_000, description="How long a ban lasts (ms); "
                               "forever if empty.")  # fmt: skip


class BanRules(BaseModel):
    auth: BanRule = Field(description="Failed sign-ins.")
    abuse: BanRule = Field(description="Rejected recipients (guessing addresses).")
    loiter: BanRule = Field(description="SMTP sessions that time out.")
    scan: BanRule = Field(description="Unparsable input and probing for web exploits.")


@router.get("/ban-rules", response_model=BanRules)
async def get_ban_rules(principal: AdminPrincipal, jmap: Jmap) -> BanRules:
    """When Stalwart bans an address by itself, and for how long."""
    try:
        return BanRules.model_validate(await stalwart.ban_rules(jmap))
    except JmapError as e:
        raise _stalwart_error(e) from e


@router.put("/ban-rules", response_model=BanRules)
async def put_ban_rules(body: BanRules, principal: AdminPrincipal, jmap: Jmap) -> BanRules:
    try:
        await stalwart.set_ban_rules(jmap, body.model_dump())
        return BanRules.model_validate(await stalwart.ban_rules(jmap))
    except JmapError as e:
        raise _stalwart_error(e) from e


# --- listeners and relay trust -----------------------------------------------------------


class ListenerOut(BaseModel):
    id: str
    name: str
    port: int | None
    protocol: str
    implicit_tls: bool
    trusted_proxies: list[str] = Field(
        description="Addresses whose connections must start with a PROXY header naming the "
        "real client. Empty: the server-wide list applies."
    )


class ListenersOut(BaseModel):
    listeners: list[ListenerOut]
    global_trusted_proxies: list[str]
    restart_hint: str = RESTART_HINT


class ProxiesIn(BaseModel):
    networks: list[str] = Field(max_length=50)


async def _listeners(jmap: Jmap) -> ListenersOut:
    return ListenersOut(
        listeners=[
            ListenerOut.model_validate(x, from_attributes=True)
            for x in await stalwart.list_listeners(jmap)
        ],
        global_trusted_proxies=await stalwart.global_trusted_proxies(jmap),
    )


@router.get("/listeners", response_model=ListenersOut)
async def listeners(principal: AdminPrincipal, jmap: Jmap) -> ListenersOut:
    """Stalwart's ports, and the relays each one trusts."""
    try:
        return await _listeners(jmap)
    except JmapError as e:
        raise _stalwart_error(e) from e


@router.put("/listeners/{listener_id}/proxies", response_model=ListenersOut)
async def set_proxies(
    listener_id: str, body: ProxiesIn, principal: AdminPrincipal, jmap: Jmap
) -> ListenersOut:
    """Trust PROXY headers from these addresses on one port (a relay in front). Takes
    effect when Stalwart restarts."""
    networks = sorted({_network(n) for n in body.networks if n.strip()})
    try:
        await stalwart.set_listener_proxies(jmap, listener_id, networks)
        server.forget_problems()
        return await _listeners(jmap)
    except JmapError as e:
        raise _stalwart_error(e) from e


@router.post("/listeners/submission", response_model=ListenersOut)
async def add_submission(principal: AdminPrincipal, jmap: Jmap) -> ListenersOut:
    """Add mail submission with STARTTLS on port 587. Takes effect when Stalwart restarts."""
    try:
        await stalwart.ensure_submission_listener(jmap)
        server.forget_problems()
        return await _listeners(jmap)
    except JmapError as e:
        raise _stalwart_error(e) from e


# --- logs ---------------------------------------------------------------------------------


class LogEntryOut(BaseModel):
    ts: str
    level: str
    event: str
    text: str
    fields: dict[str, str]
    raw: str


class LogsOut(BaseModel):
    entries: list[LogEntryOut]
    cursor: str | None = Field(description="Pass as before= for older entries.")
    scanned_all: bool = Field(description="False if the search stopped at its size limit.")
    available: bool = Field(description="Whether any log files were found.")


_last_prune = 0.0


@router.get("/logs", response_model=LogsOut)
async def logs(
    principal: AdminPrincipal,
    settings: AppSettings,
    level: Literal["trace", "debug", "info", "warn", "error"] = "info",
    kind: Literal["security", "connections", "delivery"] | None = None,
    ip: str | None = Query(None, max_length=64),
    q: str | None = Query(None, max_length=200),
    before: str | None = Query(None, max_length=100),
    limit: int = Query(200, ge=1, le=500),
) -> LogsOut:
    """Stalwart's log, newest first."""
    global _last_prune
    directory = settings.stalwart.log_dir
    if not directory:
        return LogsOut(entries=[], cursor=None, scanned_all=True, available=False)
    if time.monotonic() - _last_prune > 3600:
        _last_prune = time.monotonic()
        await asyncio.to_thread(serverlog.prune, directory, settings.stalwart.log_days)
    filters = serverlog.Filters(level=level, kind=kind, ip=ip or None, text=q or None)
    page = await asyncio.to_thread(serverlog.read, directory, filters, limit, before)
    return LogsOut(
        entries=[LogEntryOut.model_validate(e, from_attributes=True) for e in page.entries],
        cursor=page.cursor,
        scanned_all=page.scanned_all,
        available=bool(serverlog.log_files(directory)),
    )


# --- your own systems ---------------------------------------------------------------------


class TrustedSourcesIO(BaseModel):
    """Mail from your own systems (ailabox/risk/sources.py)."""

    networks: list[str] = Field(
        default_factory=list,
        max_length=sources.MAX_ENTRIES,
        description="Mail arriving from these addresses counts as authenticated, "
        "whatever its From says.",
    )
    domains: list[str] = Field(
        default_factory=list,
        max_length=sources.MAX_ENTRIES,
        description="Mail from these domains (and subdomains) that passes DMARC counts as "
        "from your own systems.",
    )


class TrustedSourcesOut(TrustedSourcesIO):
    rescoring: int = Field(0, description="Recent messages being checked again after a change.")


@router.get("/trusted-sources", response_model=TrustedSourcesOut)
async def get_trusted_sources(principal: AdminPrincipal, db: DB) -> TrustedSourcesOut:
    found = await sources.load(db)
    return TrustedSourcesOut(networks=list(found.networks), domains=list(found.domains))


@router.put("/trusted-sources", response_model=TrustedSourcesOut)
async def save_trusted_sources(
    body: TrustedSourcesIO, principal: AdminPrincipal, db: DB
) -> TrustedSourcesOut:
    """Save the list. Recent mail is checked again, so Today and Day View see the change."""
    try:
        networks = list(dict.fromkeys(sources.network(n) for n in body.networks if n.strip()))
        domains = list(dict.fromkeys(sources.domain(d) for d in body.domains if d.strip()))
    except ValueError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    new = sources.TrustedSources.of(networks, domains)
    rescoring = 0
    if new != await sources.load(db):
        await sources.save(db, new)
        rescoring = await sources.rescore_recent(db)
        await db.commit()
    return TrustedSourcesOut(
        networks=list(new.networks), domains=list(new.domains), rescoring=rescoring
    )
