"""The DNS records a mail domain needs, and checking whether they're published.

Stalwart generates the records for each domain as a zone file (``dnsZoneFile``): MX,
SPF, DKIM, DMARC, MTA-STS, TLS reporting, and records that help mail apps set
themselves up. This module turns that into rows, labels each with what it's for, and
looks each one up in public DNS.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Literal

import dns.asyncresolver
import dns.exception
import dns.resolver

Status = Literal["unchecked", "ok", "different", "missing", "error"]
Need = Literal["required", "recommended", "optional"]

LINE_RE = re.compile(r"^(\S+)\s+(?:\d+\s+)?IN\s+([A-Z]+)\s+(.*)$", re.S)
QUOTED_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
LOOKUP_TIMEOUT = 5.0


@dataclass
class Record:
    name: str  # fully qualified, no trailing dot
    type: str
    value: str  # TXT strings joined; others as written, without a trailing dot
    purpose: str
    need: Need
    status: Status = "unchecked"
    found: list[str] = field(default_factory=list)


def _bare(name: str) -> str:
    return name.strip().rstrip(".").lower()


def _classify(name: str, rtype: str, value: str) -> tuple[str, Need]:
    n = name.lower()
    if rtype == "MX":
        return "Receives mail for the domain", "required"
    if "._domainkey." in n:
        return "DKIM: the key that signs your outgoing mail", "required"
    if rtype == "TXT" and value.lower().startswith("v=spf1"):
        return "SPF: which servers may send mail for the domain", "required"
    if n.startswith("_dmarc."):
        return "DMARC: what receivers do with mail that fails checks", "required"
    if n.startswith(("_mta-sts.", "mta-sts.")):
        return "MTA-STS: require encrypted delivery to you", "recommended"
    if n.startswith("_smtp._tls."):
        return "TLS reporting: receive reports about delivery encryption", "recommended"
    return "Mail app setup (lets apps find your server)", "optional"


def parse_zone(text: str) -> list[Record]:
    """Parse Stalwart's zone file into records."""
    entries: list[str] = []
    buf = ""
    for line in text.splitlines():
        if not line.strip() and not buf:
            continue
        buf = f"{buf} {line.strip()}" if buf else line.strip()
        if buf.count("(") > buf.count(")"):
            continue  # a value split across lines
        entries.append(buf.replace("(", " ").replace(")", " "))
        buf = ""
    records = []
    for entry in entries:
        m = LINE_RE.match(entry.strip())
        if not m:
            continue
        name, rtype, rest = _bare(m.group(1)), m.group(2).upper(), m.group(3).strip()
        if rtype == "TXT":
            value = "".join(QUOTED_RE.findall(rest)) or rest.strip('"')
        else:
            value = " ".join(part.rstrip(".") for part in rest.split())
        purpose, need = _classify(name, rtype, value)
        records.append(Record(name=name, type=rtype, value=value, purpose=purpose, need=need))
    order = {"required": 0, "recommended": 1, "optional": 2}
    return sorted(records, key=lambda r: order[r.need])


def add_spf(records: list[Record], mechanism: str) -> list[Record]:
    """Allow a relay in the SPF records, e.g. ``include:spf.relay.example``, before ``-all``.

    Stalwart's records only name your own server; mail sent through a relay comes from the
    relay's servers, which SPF has to allow too.
    """
    if not mechanism:
        return records
    for r in records:
        if r.type != "TXT" or not r.value.lower().startswith("v=spf1"):
            continue
        parts = r.value.split()
        if mechanism.lower() in (p.lower() for p in parts):
            continue
        at = len(parts) - 1 if parts[-1].lower().lstrip("+-~?") == "all" else len(parts)
        r.value = " ".join([*parts[:at], mechanism, *parts[at:]])
    return records


def placeholder_host(records: list[Record]) -> bool:
    """True if Stalwart used a container id as the mail host (its hostname isn't set)."""
    for r in records:
        if r.type == "MX":
            host = r.value.split()[-1]
            return "." not in host
    return False


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def _compare(r: Record, found: list[str]) -> Status:
    if not found:
        return "missing"
    if r.type == "TXT":
        if any(_squash(f) == _squash(r.value) for f in found):
            return "ok"
        if "._domainkey." in r.name:
            want = re.search(r"p=([^;\s]+)", r.value)
            if want and any(want.group(1) in f.replace(" ", "") for f in found):
                return "ok"
        prefix = r.value.split(";")[0].split()[0].lower()  # "v=spf1", "v=DMARC1", ...
        if any(f.lower().startswith(prefix) for f in found):
            return "different"
        return "missing"
    if r.type == "MX":
        host = r.value.split()[-1].lower()
        return "ok" if any(f.split()[-1].lower() == host for f in found) else "different"
    if r.type == "SRV":
        parts = r.value.split()
        for f in found:
            got = f.split()
            if got[2:] == [x.lower() for x in parts[2:]]:  # port and target
                return "ok"
        return "different"
    return "ok" if any(f.lower() == r.value.lower() for f in found) else "different"


async def _lookup(resolver: dns.asyncresolver.Resolver, r: Record) -> None:
    try:
        answer = await resolver.resolve(r.name, r.type, lifetime=LOOKUP_TIMEOUT)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        r.found, r.status = [], "missing"
        return
    except (dns.exception.DNSException, OSError) as e:
        r.found, r.status = [f"lookup failed: {e.__class__.__name__}"], "error"
        return
    found = []
    for rdata in answer:
        if r.type == "TXT":
            found.append(b"".join(rdata.strings).decode("utf-8", "replace"))
        elif r.type == "MX":
            found.append(f"{rdata.preference} {str(rdata.exchange).rstrip('.')}")
        elif r.type == "SRV":
            found.append(
                f"{rdata.priority} {rdata.weight} {rdata.port} {str(rdata.target).rstrip('.')}"
            )
        else:
            found.append(rdata.to_text().rstrip("."))
    r.found = found
    r.status = _compare(r, found)


async def check(records: list[Record]) -> list[Record]:
    """Look every record up in DNS and set its status."""
    resolver = dns.asyncresolver.Resolver()
    await asyncio.gather(*(_lookup(resolver, r) for r in records))
    return records
