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
from ailabox.stalwart import (
    StalwartDomain,
    create_domain,
    delete_domain,
    domain_usage,
    list_domains,
    server_hostname,
    set_server_hostname,
    update_domain,
)

router = APIRouter(prefix="/admin", tags=["domains"])
DKIM_WAIT_TRIES = 10

HOST_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$")


class DnsRecordOut(BaseModel):
    name: str
    type: str
    value: str
    purpose: str
    need: Literal["required", "recommended", "optional"]
    status: Literal["unchecked", "ok", "different", "missing", "error"]
    found: list[str] = Field(description="What DNS returned, after a check.")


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
            )
            for r in records
        ],
    )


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
    except JmapError as e:
        raise _stalwart_error(e) from e
    parsed = {d.id: dns.parse_zone(d.zone_file) for d in domains}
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
    except JmapError as e:
        raise _stalwart_error(e) from e
    return _domain_out(domain, {}, dns.parse_zone(domain.zone_file))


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
    except JmapError as e:
        raise _stalwart_error(e) from e
    return _domain_out(domain, usage, dns.parse_zone(domain.zone_file))


@router.post("/domains/{domain_id}/check", response_model=DomainOut)
async def check_domain(domain_id: str, principal: AdminPrincipal, jmap: Jmap) -> DomainOut:
    """Look up each of the domain's records in public DNS."""
    try:
        domain = await _domain(jmap, domain_id)
        usage = await domain_usage(jmap)
    except JmapError as e:
        raise _stalwart_error(e) from e
    records = await dns.check(dns.parse_zone(domain.zone_file))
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
