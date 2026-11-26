"""Stalwart administration through its JMAP management objects (``x:*`` methods).

Stalwart 1.x has no REST management API. Domains, accounts and server settings are
JMAP objects in the ``urn:stalwart:jmap`` capability, called with the administrator's
own account id.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from neutron.config import Settings
from neutron.jmap.client import CORE, MAIL, STALWART, JmapClient, JmapError

ADMIN_USING = (CORE, STALWART)


@dataclass
class StalwartAccount:
    id: str
    name: str
    email_address: str
    addresses: list[str]


def client_for(settings: Settings) -> JmapClient:
    s = settings.stalwart
    return JmapClient(s.url, s.admin_user, s.admin_password.get_secret_value())


_shared: dict[int, JmapClient] = {}


def shared_client(settings: Settings) -> JmapClient:
    """One client per process, reused across requests."""
    key = id(settings)
    if key not in _shared:
        _shared[key] = client_for(settings)
    return _shared[key]


async def close_shared_clients() -> None:
    for c in _shared.values():
        await c.aclose()
    _shared.clear()


async def admin_account_id(jmap: JmapClient) -> str:
    session = await jmap.session()
    account = session.primary_accounts.get(STALWART) or session.primary_accounts.get(CORE)
    if not account:
        raise JmapError("forbidden", "The Stalwart credential has no administration account.")
    return account


async def _get_all(jmap: JmapClient, obj: str, properties: list[str] | None = None) -> list[Any]:
    admin = await admin_account_id(jmap)
    args: dict[str, Any] = {"accountId": admin, "ids": None}
    if properties:
        args["properties"] = properties
    result = await jmap.call(f"x:{obj}/get", args, ADMIN_USING)
    items: list[Any] = result.get("list", [])
    return items


async def list_accounts(jmap: JmapClient) -> list[StalwartAccount]:
    domains = {d["id"]: d["name"] for d in await _get_all(jmap, "Domain", ["name"])}
    accounts = []
    for a in await _get_all(jmap, "Account", ["name", "domainId", "emailAddress", "aliases"]):
        primary = a.get("emailAddress") or ""
        addresses = [primary] if primary else []
        for alias in (a.get("aliases") or {}).values():
            domain = domains.get(alias.get("domainId", ""))
            if domain and alias.get("enable", True):
                addresses.append(f"{alias['name']}@{domain}")
        accounts.append(
            StalwartAccount(
                id=a["id"], name=a.get("name", ""), email_address=primary, addresses=addresses
            )
        )
    return accounts


async def find_account(jmap: JmapClient, address: str) -> StalwartAccount | None:
    wanted = address.strip().lower()
    for account in await list_accounts(jmap):
        if wanted in (a.lower() for a in account.addresses):
            return account
    return None


async def can_access_mail(jmap: JmapClient, account_id: str) -> bool:
    """Check that the credential can act on this account's mail (impersonation)."""
    try:
        await jmap.call("Mailbox/get", {"accountId": account_id, "ids": []}, (CORE, MAIL))
    except JmapError:
        return False
    return True
