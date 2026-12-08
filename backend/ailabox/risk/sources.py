"""Your own systems: networks and domains whose mail counts as authenticated.

Alerts from your own servers (a RAID controller, a backup job, a router) are often sent
without DKIM or a DMARC record, so they never pass DMARC and Day View can't trust them
as monitors. An administrator can list:

- **networks**: mail that reached this server from one of these addresses counts as
  authenticated, whatever its From says. The address is the one this server saw: it is
  read from the topmost Received header, and only if this server wrote it. Lower headers
  are written by whoever sent the message and prove nothing.
- **domains**: mail from these domains (and their subdomains) that passes DMARC counts
  as from your own systems, even if you've never written to them.

Stored as one instance setting; administrators manage it in Administration → Mail
server.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox.db.models import InstanceSetting, utcnow

KEY = "trusted_sources"
MAX_ENTRIES = 50
RESCORE_DAYS = 30  # as far back as Day View's records go
# Broader than this is "the whole internet, more or less": refused.
MIN_PREFIX = {4: 8, 6: 32}

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

# Stalwart: "from HELO (REVERSE-DNS [ADDRESS] (AS…)) … by HOST (Stalwart SMTP) …". The HELO
# name is the sender's choice, but it has no spaces, so the parenthesised part after it is
# what this server saw. Anything that doesn't have this shape isn't trusted.
_RECEIVED = re.compile(r"^\s*from\s+\S+\s+\(\S+\s+\[([0-9A-Fa-f:.]+)\]", re.ASCII)
_BY = re.compile(r"\sby\s+(\S+)\s+\(Stalwart SMTP\)", re.ASCII)


@dataclass(frozen=True)
class TrustedSources:
    networks: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    _nets: tuple[IPNetwork, ...] = field(default=(), compare=False, repr=False)

    @classmethod
    def of(cls, networks: list[str], domains: list[str]) -> TrustedSources:
        nets = tuple(ipaddress.ip_network(n, strict=False) for n in networks)
        return cls(tuple(_shown(n) for n in nets), tuple(domains), nets)

    def __bool__(self) -> bool:
        return bool(self.networks or self.domains)

    def has_network(self, address: str) -> bool:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return any(ip.version == n.version and ip in n for n in self._nets)

    def has_domain(self, domain: str) -> bool:
        domain = domain.lower().rstrip(".")
        return any(domain == d or domain.endswith("." + d) for d in self.domains)


def _shown(net: IPNetwork) -> str:
    """A single address without its /32 or /128."""
    return str(net.network_address) if net.prefixlen == net.max_prefixlen else str(net)


def network(value: str) -> str:
    """A network an administrator typed, checked: "10.0.0.0/8", "203.0.113.7"."""
    try:
        net = ipaddress.ip_network(value.strip(), strict=False)
    except ValueError as e:
        raise ValueError(f"{value.strip()!r} isn't an address or network.") from e
    if net.prefixlen < MIN_PREFIX[net.version]:
        raise ValueError(f"{net} is too broad: networks can be at most /{MIN_PREFIX[net.version]}.")
    if net.is_loopback or net.is_unspecified:
        raise ValueError(f"{net} is this machine itself, not a network you run.")
    return _shown(net)


_DOMAIN = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$")


def domain(value: str) -> str:
    d = value.strip().lower().rstrip(".").removeprefix("@")
    if not _DOMAIN.match(d):
        raise ValueError(f"{value.strip()!r} isn't a domain name.")
    return d


def connecting_address(received: list[str], server_hostname: str) -> str | None:
    """The address that handed this message to this server, or None if the topmost
    Received header isn't this server's (imported mail, say) or can't be read."""
    if not received or not server_hostname:
        return None
    top = " ".join(received[0][:2000].split())
    by = _BY.search(top)
    if not by or by.group(1).lower().rstrip(".") != server_hostname.lower().rstrip("."):
        return None
    m = _RECEIVED.match(top)
    if not m:
        return None
    try:
        return str(ipaddress.ip_address(m.group(1)))
    except ValueError:
        return None


def trusted_by(
    sources: TrustedSources,
    received: list[str],
    server_hostname: str,
    sender_domain: str,
    dmarc_pass: bool,
) -> str | None:
    """Why this message is from your own systems ("network" or "domain"), or None."""
    if not sources:
        return None
    address = connecting_address(received, server_hostname)
    if address and sources.has_network(address):
        return "network"
    if dmarc_pass and sender_domain and sources.has_domain(sender_domain):
        return "domain"
    return None


async def load(db: AsyncSession) -> TrustedSources:
    row = await db.get(InstanceSetting, KEY)
    value = row.value if row else {}

    def strings(name: str) -> list[str]:
        items = value.get(name)
        return [str(x) for x in items][:MAX_ENTRIES] if isinstance(items, list) else []

    try:
        return TrustedSources.of(strings("networks"), strings("domains"))
    except ValueError:
        return TrustedSources()


async def save(db: AsyncSession, sources: TrustedSources) -> None:
    value: dict[str, object] = {
        "networks": list(sources.networks),
        "domains": list(sources.domains),
    }
    row = await db.get(InstanceSetting, KEY)
    if row is None:
        db.add(InstanceSetting(key=KEY, value=value))
    else:
        row.value = value
        row.updated_at = utcnow()


async def rescore_recent(db: AsyncSession, days: int = RESCORE_DAYS) -> int:
    """Score recent received mail again, so a change applies to it too. Records whose
    trust changes are then made again (ailabox/risk/scorer.py). Every account's: the
    setting is the whole server's."""
    result = await db.execute(
        text(
            "UPDATE message SET risk_pending = true WHERE NOT is_draft "
            "AND received_at > now() - make_interval(days => :days)"
        ),
        {"days": days},
    )
    return int(getattr(result, "rowcount", 0) or 0)
