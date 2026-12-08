"""Domain administration: add domains, see and check their DNS records, catch-all.

Administrators only. Stalwart holds the domains and creates their DKIM keys; the DNS
records come from Stalwart's zone file for each domain (see ailabox/mail/dns.py).
"""

from __future__ import annotations

import asyncio
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field

from ailabox.api.v1.mail import Jmap
from ailabox.auth.sessions import DB, AdminPrincipal, AppSettings
from ailabox.db.models import Account
from ailabox.jmap.client import JmapClient, JmapError
from ailabox.mail import dns
from ailabox.mail.relay import RelayCheckError, check_relay
from ailabox.stalwart import (
    CertificateStatus,
    Relay,
    StalwartDomain,
    certificate_status,
    create_domain,
    delete_domain,
    disable_certificates,
    domain_usage,
    enable_certificates,
    get_relay,
    list_domains,
    remove_relay,
    server_hostname,
    set_relay,
    set_server_hostname,
    update_domain,
)

router = APIRouter(prefix="/admin", tags=["domains"])
DKIM_WAIT_TRIES = 10

HOST_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$")
SPF_RE = re.compile(r"^(?:include:[a-z0-9._-]+\.[a-z0-9-]{2,63}|ip4:[0-9./]+|ip6:[0-9a-f:./]+)$")


class DnsRecordOut(BaseModel):
    name: str
    type: str
    value: str
    purpose: str
    need: Literal["required", "recommended", "optional"]
    status: Literal["unchecked", "ok", "different", "missing", "error"]
    found: list[str] = Field(description="What DNS returned, after a check.")
    hint: str = Field("", description="What to do about the record, after a check.")
    found_at: str = Field(
        "", description="Another name it was found under, usually the domain typed twice."
    )


class DomainOut(BaseModel):
    id: str
    name: str
    catch_all: str | None = Field(description="Where mail to unknown addresses goes.")
    addresses: int = Field(description="Addresses and aliases on this domain.")
    records: list[DnsRecordOut]


class ServerOut(BaseModel):
    hostname: str = Field(description="The mail server's name in DNS records; empty if unset.")
    suggested_hostname: str = Field(description="stalwart.mail_hostname from Ailabox's settings.")
    placeholder_in_records: bool = Field(
        description="The records name a container id instead of a real host: set the hostname."
    )


class DomainsOut(BaseModel):
    server: ServerOut
    domains: list[DomainOut]


class DomainIn(BaseModel):
    name: str = Field(max_length=253)


class DomainPatch(BaseModel):
    catch_all: bool = Field(
        description="Deliver mail for unknown addresses on this domain to your mailbox."
    )


class ServerIn(BaseModel):
    hostname: str = Field(max_length=253)


class RelayOut(BaseModel):
    configured: bool
    active: bool = Field(description="Outgoing mail goes through the relay.")
    host: str
    port: int
    implicit_tls: bool = Field(description="TLS from the start (usually port 465); else STARTTLS.")
    username: str
    has_password: bool = Field(description="The mail server has a password stored for it.")
    spf: str = Field(description="What the domains' SPF records allow for the relay.")


class RelayIn(BaseModel):
    host: str = Field(max_length=253)
    port: int = Field(587, ge=1, le=65535)
    implicit_tls: bool = False
    username: str = Field("", max_length=320)
    password: str | None = Field(
        None, max_length=512, description="Null keeps the stored password; empty removes it."
    )
    spf: str = Field(
        "",
        max_length=253,
        description="The relay's SPF mechanism, e.g. include:spf.relay.example (from its docs).",
    )


class RelayCheckIn(BaseModel):
    host: str = Field(max_length=253)
    port: int = Field(587, ge=1, le=65535)
    implicit_tls: bool = False
    username: str = Field("", max_length=320)
    password: str = Field("", max_length=512)


class RelayCheckOut(BaseModel):
    ok: bool
    message: str


def _stalwart_error(e: JmapError) -> HTTPException:
    if e.type == "objectIsLinked":
        return HTTPException(status.HTTP_409_CONFLICT, detail="It is still in use.")
    if e.type == "noDomain":
        return HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Add a domain first: the mail server needs one before it can be named.",
        )
    return HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Stalwart error: {e}")


def normalise_host(name: str) -> str:
    try:
        host = name.strip().rstrip(".").lower().encode("idna").decode("ascii")
    except UnicodeError as e:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="That isn't a valid domain name."
        ) from e
    if not HOST_RE.match(host):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="That isn't a valid domain name."
        )
    return host


def _domain_out(d: StalwartDomain, usage: dict[str, int], records: list[dns.Record]) -> DomainOut:
    return DomainOut(
        id=d.id,
        name=d.name,
        catch_all=d.catch_all,
        addresses=usage.get(d.id, 0),
        records=[
            DnsRecordOut(
                name=r.name,
                type=r.type,
                value=r.value,
                purpose=r.purpose,
                need=r.need,
                status=r.status,
                found=r.found,
                hint=r.hint,
                found_at=r.found_at,
            )
            for r in records
        ],
    )


async def _relay_spf(jmap: JmapClient) -> str:
    relay = await get_relay(jmap)
    return relay.spf if relay and relay.active else ""


def _records(d: StalwartDomain, spf: str) -> list[dns.Record]:
    return dns.add_spf(dns.parse_zone(d.zone_file), spf)


async def _domain(jmap: JmapClient, domain_id: str) -> StalwartDomain:
    found = next((d for d in await list_domains(jmap) if d.id == domain_id), None)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such domain.")
    return found


@router.get("/domains", response_model=DomainsOut)
async def get_domains(principal: AdminPrincipal, jmap: Jmap, settings: AppSettings) -> DomainsOut:
    """Every domain with the DNS records it needs (not yet checked), and the server name."""
    try:
        domains = await list_domains(jmap)
        usage = await domain_usage(jmap)
        hostname = await server_hostname(jmap)
        spf = await _relay_spf(jmap)
    except JmapError as e:
        raise _stalwart_error(e) from e
    parsed = {d.id: _records(d, spf) for d in domains}
    return DomainsOut(
        server=ServerOut(
            hostname=hostname,
            suggested_hostname=settings.stalwart.mail_hostname,
            placeholder_in_records=any(dns.placeholder_host(r) for r in parsed.values()),
        ),
        domains=[_domain_out(d, usage, parsed[d.id]) for d in domains],
    )


@router.post("/domains", response_model=DomainOut, status_code=status.HTTP_201_CREATED)
async def add_domain(body: DomainIn, principal: AdminPrincipal, jmap: Jmap) -> DomainOut:
    """Add a domain. Its DKIM keys are created; publish the records it lists."""
    name = normalise_host(body.name)
    try:
        if any(d.name == name for d in await list_domains(jmap)):
            raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{name} is already here.")
        domain = await add_domain_with_keys(jmap, name)
        spf = await _relay_spf(jmap)
    except JmapError as e:
        raise _stalwart_error(e) from e
    return _domain_out(domain, {}, _records(domain, spf))


async def add_domain_with_keys(jmap: JmapClient, name: str) -> StalwartDomain:
    """Create a domain and wait briefly for Stalwart to make its DKIM keys, which it does
    just after the domain, so the DNS records it lists are complete."""
    domain_id = await create_domain(jmap, name)
    domain = await _domain(jmap, domain_id)
    for _ in range(DKIM_WAIT_TRIES):
        if "._domainkey." in domain.zone_file:
            break
        await asyncio.sleep(0.5)
        domain = await _domain(jmap, domain_id)
    return domain


@router.patch("/domains/{domain_id}", response_model=DomainOut)
async def change_domain(
    domain_id: str, body: DomainPatch, principal: AdminPrincipal, db: DB, jmap: Jmap
) -> DomainOut:
    """Turn the catch-all on (to your mailbox's address) or off."""
    account = await db.get(Account, principal.account_id)
    if body.catch_all and (account is None or not account.email_address):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Link a mailbox first.")
    try:
        await _domain(jmap, domain_id)
        await update_domain(
            jmap,
            domain_id,
            {"catchAllAddress": account.email_address if body.catch_all and account else None},
        )
        domain = await _domain(jmap, domain_id)
        usage = await domain_usage(jmap)
        spf = await _relay_spf(jmap)
    except JmapError as e:
        raise _stalwart_error(e) from e
    return _domain_out(domain, usage, _records(domain, spf))


@router.post("/domains/{domain_id}/check", response_model=DomainOut)
async def check_domain(domain_id: str, principal: AdminPrincipal, jmap: Jmap) -> DomainOut:
    """Look up each of the domain's records in public DNS."""
    try:
        domain = await _domain(jmap, domain_id)
        usage = await domain_usage(jmap)
        spf = await _relay_spf(jmap)
    except JmapError as e:
        raise _stalwart_error(e) from e
    records = await dns.check(_records(domain, spf), domain.name)
    return _domain_out(domain, usage, records)


@router.delete("/domains/{domain_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_domain(domain_id: str, principal: AdminPrincipal, jmap: Jmap) -> Response:
    """Remove a domain that no address uses any more, with its DKIM keys."""
    try:
        await _domain(jmap, domain_id)
        used = (await domain_usage(jmap)).get(domain_id, 0)
        if used:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail=f"{used} address{'es' if used != 1 else ''} still use this domain.",
            )
        await delete_domain(jmap, domain_id)
    except JmapError as e:
        raise _stalwart_error(e) from e
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/server", response_model=ServerOut)
async def set_server(
    body: ServerIn, principal: AdminPrincipal, jmap: Jmap, settings: AppSettings
) -> ServerOut:
    """Set the mail server's hostname, used in MX and other records."""
    host = normalise_host(body.hostname)
    try:
        await set_server_hostname(jmap, host)
        domains = await list_domains(jmap)
    except JmapError as e:
        raise _stalwart_error(e) from e
    return ServerOut(
        hostname=host,
        suggested_hostname=settings.stalwart.mail_hostname,
        placeholder_in_records=any(
            dns.placeholder_host(dns.parse_zone(d.zone_file)) for d in domains
        ),
    )


# --- sending through a relay -------------------------------------------------------------


def _relay_out(relay: Relay | None) -> RelayOut:
    if relay is None:
        return RelayOut(
            configured=False, active=False, host="", port=587, implicit_tls=False, username="",
            has_password=False, spf="",
        )  # fmt: skip
    return RelayOut(
        configured=True,
        active=relay.active,
        host=relay.host,
        port=relay.port,
        implicit_tls=relay.implicit_tls,
        username=relay.username,
        has_password=relay.has_password,
        spf=relay.spf,
    )


@router.get("/relay", response_model=RelayOut)
async def relay_settings(principal: AdminPrincipal, jmap: Jmap) -> RelayOut:
    """The relay outgoing mail is sent through, if any. Its password is never shown."""
    try:
        return _relay_out(await get_relay(jmap))
    except JmapError as e:
        raise _stalwart_error(e) from e


@router.put("/relay", response_model=RelayOut)
async def save_relay(body: RelayIn, principal: AdminPrincipal, jmap: Jmap) -> RelayOut:
    """Send outgoing mail through this relay. Mail between your own addresses stays local."""
    host = normalise_host(body.host)
    spf = body.spf.strip().lower()
    if spf and not SPF_RE.match(spf):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The SPF entry should look like include:spf.relay.example.",
        )
    try:
        current = await get_relay(jmap)
        if body.username and body.password is None and not (current and current.has_password):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Enter the relay's password."
            )
        await set_relay(jmap, host, body.port, body.implicit_tls, body.username, body.password, spf)
        return _relay_out(await get_relay(jmap))
    except JmapError as e:
        raise _stalwart_error(e) from e


@router.delete("/relay", response_model=RelayOut)
async def delete_relay(principal: AdminPrincipal, jmap: Jmap) -> RelayOut:
    """Stop using the relay: the mail server delivers outgoing mail itself again."""
    try:
        await remove_relay(jmap)
    except JmapError as e:
        raise _stalwart_error(e) from e
    return _relay_out(None)


@router.post("/relay/check", response_model=RelayCheckOut)
async def check_relay_settings(body: RelayCheckIn, principal: AdminPrincipal) -> RelayCheckOut:
    """Connect to the relay, encrypt, and sign in, without sending anything."""
    host = normalise_host(body.host)
    try:
        await check_relay(host, body.port, body.implicit_tls, body.username, body.password)
    except RelayCheckError as e:
        return RelayCheckOut(ok=False, message=str(e))
    return RelayCheckOut(
        ok=True,
        message=f"Signed in to {host}." if body.username else f"Connected to {host}.",
    )


# --- certificates ---------------------------------------------------------------------------


class CertificateOut(BaseModel):
    names: list[str]
    issuer: str
    expires: str | None


class CertificateStatusOut(BaseModel):
    automatic: bool = Field(
        description="Certificates come from Let's Encrypt and renew themselves."
    )
    has_token: bool = Field(description="A Cloudflare API token is saved.")
    certificates: list[CertificateOut] = Field(description="Installed certificates for the domain.")
    problem: str | None = Field(None, description="Why the last attempt failed, if it did.")
    next_try: str | None = Field(None, description="When it will try again.")


class CertificateIn(BaseModel):
    cloudflare_token: str | None = Field(
        None, max_length=500, description="Null keeps the token already saved."
    )


def _cert_out(s: CertificateStatus) -> CertificateStatusOut:
    return CertificateStatusOut(
        automatic=s.automatic,
        has_token=s.has_token,
        certificates=[CertificateOut(names=c.names, issuer=c.issuer, expires=c.not_after)
                      for c in s.certificates],
        problem=s.problem,
        next_try=s.next_try,
    )  # fmt: skip


@router.get("/domains/{domain_id}/certificate", response_model=CertificateStatusOut)
async def get_certificate(
    domain_id: str, principal: AdminPrincipal, jmap: Jmap
) -> CertificateStatusOut:
    try:
        return _cert_out(await certificate_status(jmap, domain_id))
    except JmapError as e:
        raise _stalwart_error(e) from e


@router.put("/domains/{domain_id}/certificate", response_model=CertificateStatusOut)
async def set_certificate(
    domain_id: str, body: CertificateIn, principal: AdminPrincipal, jmap: Jmap, db: DB
) -> CertificateStatusOut:
    """Get certificates from Let's Encrypt for the domain and its subdomains, renewed
    automatically, proving ownership through Cloudflare DNS (no open ports needed).

    The token only adds the temporary records Let's Encrypt checks (and one TLS-reporting
    record); nothing else in the zone is changed.
    """
    token = (body.cloudflare_token or "").strip() or None
    account = await db.get(Account, principal.account_id)
    domain = await _domain(jmap, domain_id)
    contact = (account.email_address if account else None) or f"postmaster@{domain.name}"
    try:
        await enable_certificates(jmap, domain_id, token, contact)
        return _cert_out(await certificate_status(jmap, domain_id))
    except JmapError as e:
        raise _stalwart_error(e) from e


@router.delete("/domains/{domain_id}/certificate", response_model=CertificateStatusOut)
async def stop_certificate(
    domain_id: str, principal: AdminPrincipal, jmap: Jmap
) -> CertificateStatusOut:
    """Stop getting certificates (installed ones stay until they expire)."""
    try:
        await disable_certificates(jmap, domain_id)
        return _cert_out(await certificate_status(jmap, domain_id))
    except JmapError as e:
        raise _stalwart_error(e) from e
