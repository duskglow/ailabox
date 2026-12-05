"""The mail server's health, for Administration → Mail server and the admin's warning banner.

Problems are things that stop mail or quietly weaken checks, each with the fix Ailabox
can make:

- Stalwart has blocked an internal address (a relay, Docker's gateway): every
  connection that arrives through it is refused.
- Mail arrives from one internal address instead of the senders' own: a relay in front
  doesn't pass the sender's address on (PROXY protocol), so SPF, DMARC and bans all work
  on the relay's address.
- PROXY header errors: a relay sends a header Stalwart doesn't expect, or the reverse.
- No listener on 587, which Ailabox's Compose file publishes.
- No log files, so none of this can be seen.
"""

from __future__ import annotations

import asyncio
import collections
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

from ailabox import stalwart
from ailabox.config import Settings
from ailabox.jmap.client import JmapClient
from ailabox.mail import porttest, serverlog

MAIL_PROTOCOLS = ("smtp", "imap", "pop3", "manageSieve")
# Of the recent connections on port 25, how many from one internal address count as
# "mail arrives through something that hides the sender".
RELAYED_SHARE = 0.6
RELAYED_MIN = 5
# PROXY header errors older than this are history (a setting since fixed, a test).
PROXY_ERROR_WINDOW = timedelta(hours=6)
SUBMISSION_PORT = stalwart.SUBMISSION_PORT


@dataclass
class Problem:
    code: str  # blocked_internal | relayed_without_proxy | proxy_error | no_submission | no_logs
    message: str
    address: str | None = None
    ids: list[str] = field(default_factory=list)  # blocked entries to remove
    listener_id: str | None = None
    port: int | None = None


def _recent(settings: Settings, event: str, limit: int = 300) -> list[serverlog.Entry]:
    filters = serverlog.Filters(level="info", text=f"({event})")
    return serverlog.read(settings.stalwart.log_dir, filters, limit=limit).entries


async def problems(jmap: JmapClient, settings: Settings) -> list[Problem]:
    found: list[Problem] = []
    blocked = await stalwart.list_blocked(jmap)
    listeners = await stalwart.list_listeners(jmap)
    by_port = {x.port: x for x in listeners}

    internal: dict[str, list[stalwart.IpEntry]] = collections.defaultdict(list)
    for entry in blocked:
        if porttest.is_internal(entry.address):
            internal[entry.address].append(entry)
    for address, entries in internal.items():
        reason = {"portScanning": "port scanning", "authFailure": "failed sign-ins",
                  "rcptToFailure": "rejected recipients", "loitering": "idle sessions"}.get(
            entries[0].reason or "", entries[0].reason or "a manual block")  # fmt: skip
        found.append(
            Problem(
                code="blocked_internal",
                message=(
                    f"Stalwart refuses every connection from {address}, an internal address "
                    f"(blocked for {reason}). If a relay, a proxy or Docker's port mapping "
                    "sends connections from there, everyone behind it is shut out."
                ),
                address=address,
                ids=[e.id for e in entries],
            )
        )

    if SUBMISSION_PORT not in by_port:
        found.append(
            Problem(
                code="no_submission",
                message=(
                    "Nothing listens on port 587 (mail submission with STARTTLS), which mail "
                    "apps use to send. Connections to it are closed straight away."
                ),
                port=SUBMISSION_PORT,
            )
        )

    if settings.stalwart.log_dir:
        if not serverlog.log_files(settings.stalwart.log_dir):
            found.append(
                Problem(
                    code="no_logs",
                    message=(
                        f"There are no Stalwart log files in {settings.stalwart.log_dir}. "
                        "Ailabox's Compose file shares Stalwart's log folder with Ailabox; "
                        "without it, problems here can't be seen."
                    ),
                )
            )
        else:
            found += await asyncio.to_thread(_log_problems, settings, by_port)
    return found


def _log_problems(
    settings: Settings, by_port: dict[int | None, stalwart.Listener]
) -> list[Problem]:
    found: list[Problem] = []
    smtp = by_port.get(25)
    ehlos = [e for e in _recent(settings, "smtp.ehlo") if e.fields.get("localPort") == "25"]
    ips = collections.Counter(
        serverlog.plain_ip(e.fields.get("remoteIp", "")) for e in ehlos
        if "ailabox-check-" not in e.fields.get("domain", "")
    )  # fmt: skip
    total = sum(ips.values())
    if total >= RELAYED_MIN:
        ip, n = ips.most_common(1)[0]
        if porttest.is_internal(ip) and n / total >= RELAYED_SHARE:
            found.append(
                Problem(
                    code="relayed_without_proxy",
                    message=(
                        f"{n} of the last {total} connections on port 25 came from {ip}, an "
                        "internal address, not from the senders. A relay or proxy in front "
                        "of the mail server hides their addresses, so SPF and DMARC are "
                        "checked against the wrong address and one ban shuts everyone out. "
                        "Make the relay send a PROXY header (nginx: proxy_protocol on;) and "
                        f"trust {ip} on port 25."
                    ),
                    address=ip,
                    listener_id=smtp.id if smtp else None,
                    port=25,
                )
            )
    seen: set[tuple[str, str]] = set()
    since = (datetime.now(UTC) - PROXY_ERROR_WINDOW).strftime("%Y-%m-%dT%H:%M:%SZ")
    for e in _recent(settings, "network.proxy-error", limit=50):
        if e.ts < since:
            break  # newest first: the rest are older still
        ip = serverlog.plain_ip(e.fields.get("remoteIp", ""))
        port = e.fields.get("localPort", "")
        if (ip, port) in seen:
            continue
        seen.add((ip, port))
        reason = e.fields.get("reason", "")
        found.append(
            Problem(
                code="proxy_error",
                message=(
                    f"A connection from {ip} on port {port} was closed because it didn't "
                    f"start with a valid PROXY header ({reason or 'no reason given'}, "
                    f"last at {e.ts}). Stalwart trusts {ip} as a relay there, so everything "
                    "from it must start with one."
                ),
                address=ip,
                port=int(port) if port.isdigit() else None,
            )
        )
    return found


# The banner checks often; Stalwart is asked at most once a minute per process.
_cache: tuple[float, list[Problem]] | None = None
_CACHE_SECONDS = 60.0


async def cached_problems(jmap: JmapClient, settings: Settings) -> list[Problem]:
    global _cache
    now = time.monotonic()
    if _cache is None or now - _cache[0] > _CACHE_SECONDS:
        _cache = (now, await problems(jmap, settings))
    return _cache[1]


def forget_problems() -> None:
    global _cache
    _cache = None


# --- connection tests -----------------------------------------------------------------


async def run_tests(
    jmap: JmapClient, settings: Settings, port: int | None = None
) -> tuple[str, list[porttest.Result]]:
    """(the public host name tested, results inside and outside for each mail port)."""
    listeners = [
        x for x in await stalwart.list_listeners(jmap)
        if x.protocol in MAIL_PROTOCOLS and x.port and (port is None or x.port == port)
    ]  # fmt: skip
    global_proxies = await stalwart.global_trusted_proxies(jmap)
    inside_host = urlparse(settings.stalwart.url).hostname or "stalwart"
    public_host = await stalwart.server_hostname(jmap) or settings.stalwart.mail_hostname
    started = porttest.now_iso()
    jobs = []
    for x in listeners:
        assert x.port is not None
        target = porttest.Target(
            port=x.port, name=x.name, protocol=x.protocol, implicit_tls=x.implicit_tls,
            trusted_proxies=x.trusted_proxies or global_proxies,
        )  # fmt: skip
        jobs.append(porttest.check_port(inside_host, target, "inside", verify=False))
        jobs.append(porttest.check_port(public_host, target, "outside", verify=True))
    results = list(await asyncio.gather(*jobs))
    if settings.stalwart.log_dir:
        await _seen_as(settings, results, started)
    forget_problems()
    return public_host, results


async def _seen_as(settings: Settings, results: list[porttest.Result], after: str) -> None:
    """Fill in the address Stalwart logged for each SMTP test, once the log has it."""
    wanted = [r for r in results if r.ehlo and r.ok]
    for _ in range(4):
        if not wanted:
            return
        await asyncio.sleep(0.75)
        for r in list(wanted):
            assert r.ehlo is not None
            hit = await asyncio.to_thread(
                serverlog.find_connection, settings.stalwart.log_dir, r.port, after, r.ehlo
            )
            if hit:
                r.seen_as = hit["remote_ip"]
                wanted.remove(r)
    for r in results:
        if r.where == "outside" and r.seen_as and porttest.is_internal(r.seen_as):
            r.message += (
                f" But Stalwart saw it come from {r.seen_as}, an internal address, not from "
                "this server's public address: something in front hides the real sender."
            )
