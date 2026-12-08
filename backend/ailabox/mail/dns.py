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
    hint: str = ""  # what to do about it, after a check
    found_at: str = ""  # another name it was found under (the domain typed twice)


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


def _is_spf(value: str) -> bool:
    return value.lower().split(" ", 1)[0] == "v=spf1"


def _compare(r: Record, found: list[str]) -> Status:
    if not found:
        return "missing"
    if r.type == "TXT":
        if _is_spf(r.value) and sum(_is_spf(f) for f in found) > 1:
            return "different"  # more than one SPF record is an error for receivers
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
        target = [x.lower() for x in r.value.split()[2:]]  # port and target
        if any([x.lower() for x in f.split()[2:]] == target for f in found):
            return "ok"
        return "different"
    return "ok" if any(f.lower() == r.value.lower() for f in found) else "different"


def _relative(name: str, domain: str) -> str:
    """The name as most DNS providers want it typed: ``@``, or the part before the domain."""
    if name == domain:
        return "@"
    if name.endswith("." + domain):
        return name[: -len(domain) - 1]
    return name


def _article(rtype: str) -> str:
    return "an" if rtype in ("A", "AAAA", "MX", "SRV") else "a"


def hint(r: Record, domain: str = "") -> str:
    """A short note on what to do about a checked record."""
    short = _relative(r.name, domain) if domain else r.name
    if r.found_at:
        return (
            f"Found at {r.found_at} instead: your DNS provider added the domain to the name. "
            f"Enter the name as {short}."
        )
    if r.status == "error":
        return (
            "The lookup failed or timed out. Try again; if it keeps failing, check that the "
            "server can reach a DNS resolver."
        )
    if r.status == "missing":
        return (
            f"Add {_article(r.type)} {r.type} record named {short} with the value shown. "
            "New records can take a few minutes, sometimes hours, to appear."
        )
    if r.status == "ok":
        if r.type == "MX":
            want = r.value.split()[-1].lower()
            others = [f.split()[-1] for f in r.found if f.split()[-1].lower() != want]
            if others:
                return (
                    f"Other MX records ({', '.join(others)}) can receive mail for the domain "
                    "too. Remove them unless you mean to use them."
                )
        return ""
    # different
    if r.type == "TXT" and _is_spf(r.value):
        if sum(_is_spf(f) for f in r.found) > 1:
            return (
                "There's more than one SPF record, so receivers ignore them all. Merge them "
                "into a single record."
            )
        return (
            "A different SPF record is published. Replace it with this one, keeping any "
            "include: entries for other services that send mail for you."
        )
    if r.type == "TXT" and "._domainkey." in r.name:
        return "A different key is published under this name. Replace it with the value shown."
    if r.type == "TXT" and r.name.startswith("_dmarc."):
        return (
            "A different DMARC policy is published. That's fine if you chose it; "
            "otherwise replace it with the value shown."
        )
    if r.type == "MX":
        return (
            "Mail for the domain goes to another server. Replace those MX records with this "
            "one, or mail won't reach Ailabox."
        )
    return f"The {r.type} record has a different value. Change it to the value shown."


async def _resolve(resolver: dns.asyncresolver.Resolver, name: str, rtype: str) -> list[str]:
    """The values published for a name, as text; raises the resolver's exceptions."""
    answer = await resolver.resolve(name, rtype, lifetime=LOOKUP_TIMEOUT)
    found = []
    for rdata in answer:
        if rtype == "TXT":
            found.append(b"".join(rdata.strings).decode("utf-8", "replace"))
        elif rtype == "MX":
            found.append(f"{rdata.preference} {str(rdata.exchange).rstrip('.') or '.'}")
        elif rtype == "SRV":
            found.append(
                f"{rdata.priority} {rdata.weight} {rdata.port} {str(rdata.target).rstrip('.')}"
            )
        else:
            found.append(rdata.to_text().rstrip("."))
    return found


async def _lookup(resolver: dns.asyncresolver.Resolver, r: Record, domain: str) -> None:
    try:
        r.found = await _resolve(resolver, r.name, r.type)
        r.status = _compare(r, r.found)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        r.found, r.status = [], "missing"
    except (dns.exception.DNSException, OSError) as e:
        r.found, r.status = [f"lookup failed: {e.__class__.__name__}"], "error"
    if r.status == "missing" and domain:
        # A common slip: the full name typed where the provider adds the domain itself.
        doubled = f"{r.name}.{domain}"
        try:
            found = await _resolve(resolver, doubled, r.type)
        except (dns.exception.DNSException, OSError):
            found = []
        if _compare(r, found) == "ok":
            r.found, r.found_at = found, doubled
    r.hint = hint(r, domain)


async def check(records: list[Record], domain: str = "") -> list[Record]:
    """Look every record up in DNS and set its status and hint.

    With ``domain``, a missing record is also looked for under its name with the domain
    added again, what you get by typing the full name where a provider wants it short.
    """
    resolver = dns.asyncresolver.Resolver()
    await asyncio.gather(*(_lookup(resolver, r, domain) for r in records))
    return records
