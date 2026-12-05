"""First run: give your Ailabox account a mailbox.

Ailabox comes with its own mail server (Stalwart). An administrator either creates a new
mailbox there, adding its domain if it's new, or links one that already exists. Mail
from another provider is brought in afterwards with an import.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from ailabox.api.v1.addresses import LOCAL_RE
from ailabox.api.v1.domains import add_domain_with_keys, normalise_host
from ailabox.api.v1.mail import Jmap, MailboxLink, link_found
from ailabox.auth.sessions import DB, AdminPrincipal, AppSettings
from ailabox.config import Settings
from ailabox.db.models import Account
from ailabox.jmap.client import JmapClient, JmapError
from ailabox.stalwart import (
    StalwartAccount,
    create_account,
    delete_domain,
    list_accounts,
    list_domains,
    server_hostname,
    set_server_hostname,
)

router = APIRouter(tags=["mail"])
DEFAULT_MAIL_HOSTNAME = "mail.example.com"  # the setting's placeholder default


class MailboxSetupOut(BaseModel):
    domains: list[str] = Field(description="Domains the mail server already has.")
    suggested_domain: str | None = Field(
        description="The domain to offer for a new mailbox: the first one on the server, or "
        "one taken from the mail server's host name."
    )
    existing: list[str] = Field(
        description="Mailboxes already on the server that no Ailabox account uses."
    )


class MailboxCreateIn(BaseModel):
    address: str = Field(min_length=3, max_length=320)
    password: str = Field(
        min_length=8,
        max_length=256,
        description="The password mail apps (phones, Thunderbird) sign in with, along with "
        "the address. Ailabox doesn't need it and doesn't keep it.",
    )


class MailboxCreated(BaseModel):
    link: MailboxLink
    domain: str
    domain_added: bool = Field(description="The domain was new: its DNS records need adding.")


def _suggested_domain(domains: list[str], mail_hostname: str) -> str | None:
    if domains:
        return domains[0]
    labels = mail_hostname.split(".")
    if len(labels) >= 3 and mail_hostname != DEFAULT_MAIL_HOSTNAME:
        return ".".join(labels[1:])
    return None


@router.get("/mailbox/setup", response_model=MailboxSetupOut)
async def mailbox_setup(
    principal: AdminPrincipal, db: DB, jmap: Jmap, settings: AppSettings
) -> MailboxSetupOut:
    """What the first-run screen needs: the server's domains and its unused mailboxes."""
    try:
        domains = [d.name for d in await list_domains(jmap)]
        accounts = await list_accounts(jmap)
    except JmapError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Stalwart error: {e}") from e
    linked = set((await db.scalars(select(Account.jmap_account_id))).all())
    return MailboxSetupOut(
        domains=domains,
        suggested_domain=_suggested_domain(domains, settings.stalwart.mail_hostname),
        existing=sorted(
            a.email_address for a in accounts if a.email_address and a.id not in linked
        ),
    )


@router.post("/mailbox/create", response_model=MailboxCreated)
async def create_mailbox(
    body: MailboxCreateIn, principal: AdminPrincipal, db: DB, jmap: Jmap, settings: AppSettings
) -> MailboxCreated:
    """Create a mailbox on the mail server and link it to this account.

    A new domain is added to the server first, with its DKIM keys. If the server has no
    host name yet, it gets the one chosen during setup (stalwart.mail_hostname), so the
    domain's DNS records name it rather than an internal container name.
    """
    account = await db.get(Account, principal.account_id)
    assert account is not None
    if account.jmap_account_id:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="You already have a mailbox.")
    return await create_and_link(db, jmap, settings, account.id, body.address, body.password)


async def create_and_link(
    db: DB,
    jmap: JmapClient,
    settings: Settings,
    account_id: uuid.UUID,
    address_in: str,
    password: str,
) -> MailboxCreated:
    """Create a mailbox (adding its domain if new) and link it to account_id."""
    local, at, domain_part = address_in.strip().lower().rpartition("@")
    if not at or not LOCAL_RE.match(local):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Use an address like you@example.com: letters, digits, dots, dashes "
            "and underscores before the @.",
        )
    host = normalise_host(domain_part)
    address = f"{local}@{host}"
    try:
        domain = next((d for d in await list_domains(jmap) if d.name == host), None)
        added = domain is None
        if domain is None:
            domain = await add_domain_with_keys(jmap, host)
        try:
            # After the domain exists: Stalwart needs a valid default domain to save its
            # settings, and this one can be it.
            hostname = settings.stalwart.mail_hostname
            if hostname and hostname != DEFAULT_MAIL_HOSTNAME and not await server_hostname(jmap):
                await set_server_hostname(jmap, hostname, default_domain_id=domain.id)
            jmap_id = await create_account(jmap, local, domain.id, password)
        except JmapError:
            if added:  # don't leave behind a domain nobody asked for in the end
                await delete_domain(jmap, domain.id)
            raise
    except JmapError as e:
        if e.type == "primaryKeyViolation":
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail=f"{address} is already on this server. To use it, choose "
                "“Use a mailbox that's already on this server”.",
            ) from e
        if e.type == "invalidProperties":
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=e.description or "The mail server didn't accept that password.",
            ) from e
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Stalwart error: {e}") from e
    found = StalwartAccount(id=jmap_id, name=local, email_address=address, addresses=[address])
    link = await link_found(db, jmap, account_id, found)
    return MailboxCreated(link=link, domain=host, domain_added=added)
