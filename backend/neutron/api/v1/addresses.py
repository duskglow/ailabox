"""Addresses: the linked mailbox's own address and its aliases.

Aliases live on the Stalwart account. Stalwart gives each one a sending identity, so
you can send from it, and Neutron replies from whichever address a message was sent
to. Turning an alias off makes the server refuse mail to it; your existing mail is
untouched. Creating or changing addresses claims addresses on the server, so it's for
administrators.
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from neutron.api.v1.mail import Jmap, Linked
from neutron.auth.sessions import DB, AdminPrincipal
from neutron.db.models import Account
from neutron.jmap.client import JmapClient, JmapError
from neutron.stalwart import (
    Alias,
    StalwartDomain,
    account_aliases,
    find_account,
    list_domains,
    set_account_aliases,
)

router = APIRouter(tags=["addresses"])

LOCAL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,62}[a-z0-9])?$")
RANDOM_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alikes


class AddressOut(BaseModel):
    address: str
    primary: bool = Field(description="The mailbox's own address; it can't be changed here.")
    enabled: bool = Field(description="False: the server refuses mail to this address.")
    note: str
    domain: str
    received: int = Field(description="Messages in your mail addressed to it (To or Cc).")
    last_received: datetime | None


class AddressBook(BaseModel):
    addresses: list[AddressOut]
    domains: list[str] = Field(description="Domains new addresses can use.")


class AddressIn(BaseModel):
    domain: str = Field(max_length=253)
    local_part: str | None = Field(
        default=None, max_length=64, description="Leave out for a random address."
    )
    site: str | None = Field(
        default=None,
        max_length=60,
        description="For a random address: who it's for. It starts the address and the note.",
    )
    note: str | None = Field(default=None, max_length=200)


class AddressPatch(BaseModel):
    enabled: bool | None = None
    note: str | None = Field(default=None, max_length=200)


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:30].strip("-")


def random_local_part(site: str | None) -> str:
    token = "".join(secrets.choice(RANDOM_ALPHABET) for _ in range(6))
    slug = _slug(site or "")
    return (
        f"{slug}.{token}" if slug else "".join(secrets.choice(RANDOM_ALPHABET) for _ in range(10))
    )


def _stalwart_error(e: JmapError) -> HTTPException:
    return HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Stalwart error: {e}")


async def _load(
    jmap: JmapClient, account: Account
) -> tuple[str, list[Alias], list[StalwartDomain]]:
    assert account.jmap_account_id
    try:
        primary, aliases = await account_aliases(jmap, account.jmap_account_id)
        domains = await list_domains(jmap)
    except JmapError as e:
        raise _stalwart_error(e) from e
    return primary, aliases, domains


async def _book(db: DB, account: Account, jmap: JmapClient) -> AddressBook:
    primary, aliases, domains = await _load(jmap, account)
    names = {d.id: d.name for d in domains}
    rows: list[tuple[str, bool, bool, str]] = [(primary.lower(), True, True, "")]
    rows += [
        (f"{a.name}@{names.get(a.domain_id, '?')}".lower(), False, a.enabled, a.note)
        for a in aliases
    ]
    stats = {
        r.addr: (r.n, r.last)
        for r in (
            await db.execute(
                text(
                    """
                    SELECT lower(a->>'email') AS addr, count(DISTINCT m.id) AS n,
                           max(m.received_at) AS last
                    FROM message m
                    CROSS JOIN LATERAL jsonb_array_elements(m."to" || m.cc) a
                    WHERE m.account_id = :a AND lower(a->>'email') = ANY(:addrs)
                    GROUP BY 1
                    """
                ),
                {"a": account.id, "addrs": [r[0] for r in rows]},
            )
        ).all()
    }
    return AddressBook(
        addresses=[
            AddressOut(
                address=addr,
                primary=is_primary,
                enabled=enabled,
                note=note,
                domain=addr.rsplit("@", 1)[-1],
                received=stats.get(addr, (0, None))[0],
                last_received=stats.get(addr, (0, None))[1],
            )
            for addr, is_primary, enabled, note in rows
        ],
        domains=[d.name for d in domains],
    )


@router.get("/addresses", response_model=AddressBook)
async def list_addresses(account: Linked, db: DB, jmap: Jmap) -> AddressBook:
    """Your addresses, with how much mail each has received."""
    return await _book(db, account, jmap)


async def _admin_account(principal: AdminPrincipal, db: DB) -> Account:
    account = await db.get(Account, principal.account_id)
    if account is None or not account.jmap_account_id:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="No mailbox is linked yet.")
    return account


def _find(aliases: list[Alias], domains: list[StalwartDomain], address: str) -> int:
    names = {d.id: d.name for d in domains}
    wanted = address.strip().lower()
    for i, a in enumerate(aliases):
        if f"{a.name}@{names.get(a.domain_id, '')}".lower() == wanted:
            return i
    raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such alias.")


@router.post("/addresses", response_model=AddressOut, status_code=status.HTTP_201_CREATED)
async def create_address(
    body: AddressIn, principal: AdminPrincipal, db: DB, jmap: Jmap
) -> AddressOut:
    """Add an alias: a name you choose, or a random one (optionally for a site)."""
    account = await _admin_account(principal, db)
    assert account.jmap_account_id
    _, aliases, domains = await _load(jmap, account)
    domain = next((d for d in domains if d.name == body.domain.strip().lower()), None)
    if domain is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="That domain isn't on this server.")
    if body.local_part:
        local = body.local_part.strip().lower()
        if not LOCAL_RE.match(local):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Use letters, digits, dots, dashes or underscores (no + or spaces).",
            )
    else:
        local = random_local_part(body.site)
    address = f"{local}@{domain.name}"
    try:
        mine = any(a.name == local and a.domain_id == domain.id for a in aliases)
        if mine or await find_account(jmap, address):
            raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{address} is already in use.")
        note = (body.note or "").strip() or (body.site or "").strip()
        aliases.append(Alias(name=local, domain_id=domain.id, enabled=True, note=note))
        await set_account_aliases(jmap, account.jmap_account_id, aliases)
    except JmapError as e:
        raise _stalwart_error(e) from e
    return AddressOut(
        address=address,
        primary=False,
        enabled=True,
        note=note,
        domain=domain.name,
        received=0,
        last_received=None,
    )


@router.patch("/addresses/{address}", response_model=AddressOut)
async def update_address(
    address: str, body: AddressPatch, principal: AdminPrincipal, db: DB, jmap: Jmap
) -> AddressOut:
    """Turn an alias off or on, or change its note."""
    account = await _admin_account(principal, db)
    assert account.jmap_account_id
    _, aliases, domains = await _load(jmap, account)
    i = _find(aliases, domains, address)
    if body.enabled is not None:
        aliases[i].enabled = body.enabled
    if body.note is not None:
        aliases[i].note = body.note.strip()
    try:
        await set_account_aliases(jmap, account.jmap_account_id, aliases)
    except JmapError as e:
        raise _stalwart_error(e) from e
    book = await _book(db, account, jmap)
    return next(a for a in book.addresses if a.address == address.strip().lower())


@router.delete("/addresses/{address}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_address(address: str, principal: AdminPrincipal, db: DB, jmap: Jmap) -> Response:
    """Remove an alias. Mail already received stays; new mail to it is refused."""
    account = await _admin_account(principal, db)
    assert account.jmap_account_id
    _, aliases, domains = await _load(jmap, account)
    del aliases[_find(aliases, domains, address)]
    try:
        await set_account_aliases(jmap, account.jmap_account_id, aliases)
    except JmapError as e:
        raise _stalwart_error(e) from e
    return Response(status_code=status.HTTP_204_NO_CONTENT)
