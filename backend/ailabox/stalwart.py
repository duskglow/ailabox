"""Stalwart administration through its JMAP management objects (``x:*`` methods).

Stalwart 1.x has no REST management API. Domains, accounts and server settings are
JMAP objects in the ``urn:stalwart:jmap`` capability, called with the administrator's
own account id.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ailabox.config import Settings
from ailabox.jmap.client import CORE, MAIL, STALWART, JmapClient, JmapError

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


async def create_account(jmap: JmapClient, local_part: str, domain_id: str, password: str) -> str:
    """Create a user whose address is local_part@domain. Mail apps sign in with that
    address and the password. Stalwart refuses an address that's in use
    (primaryKeyViolation) and a password it finds too weak (invalidProperties)."""
    result = await _set(
        jmap,
        "Account",
        {
            "create": {
                "a": {
                    "@type": "User",
                    "name": local_part,
                    "domainId": domain_id,
                    "credentials": {"0": {"@type": "Password", "secret": password}},
                }
            }
        },
    )
    created: str = result["created"]["a"]["id"]
    return created


async def find_account(jmap: JmapClient, address: str) -> StalwartAccount | None:
    wanted = address.strip().lower()
    for account in await list_accounts(jmap):
        if wanted in (a.lower() for a in account.addresses):
            return account
    return None


async def _set(jmap: JmapClient, obj: str, args: dict[str, Any]) -> dict[str, Any]:
    """Call x:{obj}/set, raising JmapError if anything wasn't created, updated or destroyed."""
    admin = await admin_account_id(jmap)
    result = await jmap.call(f"x:{obj}/set", {"accountId": admin, **args}, ADMIN_USING)
    for key in ("notCreated", "notUpdated", "notDestroyed"):
        for problem in (result.get(key) or {}).values():
            description = problem.get("description") or ""
            if problem.get("type") == "objectIsLinked":
                description = "it is still in use"
            raise JmapError(problem.get("type", "unknown"), description, f"x:{obj}/set")
    return result


# --- domains ---------------------------------------------------------------------------


@dataclass
class StalwartDomain:
    id: str
    name: str
    catch_all: str | None
    zone_file: str


async def list_domains(jmap: JmapClient) -> list[StalwartDomain]:
    items = await _get_all(jmap, "Domain", ["name", "catchAllAddress", "dnsZoneFile"])
    domains = [
        StalwartDomain(
            id=d["id"],
            name=d["name"],
            catch_all=d.get("catchAllAddress"),
            zone_file=d.get("dnsZoneFile") or "",
        )
        for d in items
    ]
    return sorted(domains, key=lambda d: d.name)


async def create_domain(jmap: JmapClient, name: str) -> str:
    """Add a domain. Stalwart creates its DKIM keys."""
    result = await _set(jmap, "Domain", {"create": {"d": {"name": name}}})
    created: str = result["created"]["d"]["id"]
    return created


async def update_domain(jmap: JmapClient, domain_id: str, patch: dict[str, Any]) -> None:
    await _set(jmap, "Domain", {"update": {domain_id: patch}})


async def delete_domain(jmap: JmapClient, domain_id: str) -> None:
    """Remove a domain and its DKIM keys. Check that no address uses it first.

    If it's the server's default domain, another domain becomes the default: Stalwart
    lets the default point at a deleted domain, and then refuses every later change to
    its system settings (validationFailed, defaultDomainId Required).
    """
    if await _system_setting(jmap, "defaultDomainId") == domain_id:
        others = [d.id for d in await list_domains(jmap) if d.id != domain_id]
        if others:
            await _set(
                jmap, "SystemSettings", {"update": {"singleton": {"defaultDomainId": others[0]}}}
            )
    keys = [
        k["id"]
        for k in await _get_all(jmap, "DkimSignature", ["domainId"])
        if k.get("domainId") == domain_id
    ]
    if keys:
        await _set(jmap, "DkimSignature", {"destroy": keys})
    await _set(jmap, "Domain", {"destroy": [domain_id]})


async def domain_usage(jmap: JmapClient) -> dict[str, int]:
    """How many addresses (account addresses and aliases) each domain id has."""
    counts: dict[str, int] = {}
    for a in await _get_all(jmap, "Account", ["domainId", "aliases"]):
        if a.get("domainId"):
            counts[a["domainId"]] = counts.get(a["domainId"], 0) + 1
        for alias in (a.get("aliases") or {}).values():
            d = alias.get("domainId")
            if d:
                counts[d] = counts.get(d, 0) + 1
    return counts


async def reload_settings(jmap: JmapClient) -> None:
    """Make the running server use saved settings. Most of Stalwart's settings (outgoing
    routes, the host name in DNS records) are only read on a reload or restart. A reload
    with a configuration error changes nothing."""
    await _set(jmap, "Action", {"create": {"a": {"@type": "ReloadSettings"}}})


async def _system_setting(jmap: JmapClient, name: str) -> Any:
    return await _system_setting_of(jmap, "SystemSettings", name)


async def server_hostname(jmap: JmapClient) -> str:
    hostname: str = await _system_setting(jmap, "defaultHostname") or ""
    return hostname


async def set_server_hostname(
    jmap: JmapClient, hostname: str, default_domain_id: str | None = None
) -> None:
    """Set the server's host name.

    Stalwart checks the whole settings object on every change, so a default domain that
    no longer exists is repaired at the same time: it becomes default_domain_id, or the
    first domain. With no domains at all, Stalwart refuses the change.
    """
    patch: dict[str, Any] = {"defaultHostname": hostname}
    current = await _system_setting(jmap, "defaultDomainId")
    domain_ids = [d.id for d in await list_domains(jmap)]
    if current not in domain_ids:
        fallback = default_domain_id or (domain_ids[0] if domain_ids else None)
        if fallback is None:
            raise JmapError(
                "noDomain",
                "add a domain first: the mail server needs a default domain",
                "x:SystemSettings/set",
            )
        patch["defaultDomainId"] = fallback
    await _set(jmap, "SystemSettings", {"update": {"singleton": patch}})
    await reload_settings(jmap)


# --- aliases ---------------------------------------------------------------------------


@dataclass
class Alias:
    name: str  # local part
    domain_id: str
    enabled: bool
    note: str


async def account_aliases(jmap: JmapClient, account_id: str) -> tuple[str, list[Alias]]:
    """An account's primary address and its aliases."""
    admin = await admin_account_id(jmap)
    result = await jmap.call(
        "x:Account/get",
        {"accountId": admin, "ids": [account_id], "properties": ["emailAddress", "aliases"]},
        ADMIN_USING,
    )
    if not result.get("list"):
        raise JmapError("notFound", "The Stalwart account no longer exists.", "x:Account/get")
    a = result["list"][0]
    aliases = [
        Alias(
            name=v.get("name", ""),
            domain_id=v.get("domainId", ""),
            enabled=v.get("enable", True),
            note=v.get("description") or "",
        )
        for _, v in sorted((a.get("aliases") or {}).items(), key=lambda kv: int(kv[0]))
    ]
    return a.get("emailAddress") or "", aliases


async def set_account_aliases(jmap: JmapClient, account_id: str, aliases: list[Alias]) -> None:
    """Replace an account's aliases. Stalwart adds or removes their sending identities."""
    value = {
        str(i): {
            "name": a.name,
            "domainId": a.domain_id,
            "enable": a.enabled,
            "description": a.note or None,
        }
        for i, a in enumerate(aliases)
    }
    await _set(jmap, "Account", {"update": {account_id: {"aliases": value}}})


async def can_access_mail(jmap: JmapClient, account_id: str) -> bool:
    """Check that the credential can act on this account's mail (impersonation)."""
    try:
        await jmap.call("Mailbox/get", {"accountId": account_id, "ids": []}, (CORE, MAIL))
    except JmapError:
        return False
    return True


# --- sending through a relay (smarthost) ------------------------------------------------

RELAY_ROUTE = "ailabox-relay"
DIRECT_ROUTE = "mx"
_SPF_NOTE = re.compile(r"\(SPF: ([^)]+)\)")


@dataclass
class Relay:
    host: str
    port: int
    implicit_tls: bool
    username: str
    has_password: bool
    spf: str  # the SPF mechanism for the relay, e.g. "include:spf.relay.example"; may be ""
    active: bool  # outgoing mail actually goes through it


async def _relay_route(jmap: JmapClient) -> dict[str, Any] | None:
    routes = await _get_all(jmap, "MtaRoute")
    return next((r for r in routes if r.get("name") == RELAY_ROUTE), None)


async def _route_expression(jmap: JmapClient) -> dict[str, Any]:
    expr = await _system_setting_of(jmap, "MtaOutboundStrategy", "route")
    return dict(expr or {"match": {}, "else": f"'{DIRECT_ROUTE}'"})


async def _system_setting_of(jmap: JmapClient, obj: str, name: str) -> Any:
    admin = await admin_account_id(jmap)
    result = await jmap.call(
        f"x:{obj}/get",
        {"accountId": admin, "ids": ["singleton"], "properties": [name]},
        ADMIN_USING,
    )
    items = result.get("list") or [{}]
    return items[0].get(name)


async def _route_remote_mail(jmap: JmapClient, route: str) -> None:
    """Send mail for other domains through ``route``. Local delivery is left as it is:
    only the expression's fallback (``else``) changes."""
    expr = await _route_expression(jmap)
    expr["else"] = f"'{route}'"
    await _set(jmap, "MtaOutboundStrategy", {"update": {"singleton": {"route": expr}}})


async def get_relay(jmap: JmapClient) -> Relay | None:
    route = await _relay_route(jmap)
    if route is None:
        return None
    note = _SPF_NOTE.search(route.get("description") or "")
    secret = route.get("authSecret") or {}
    expr = await _route_expression(jmap)
    return Relay(
        host=route.get("host") or "",
        port=int(route.get("port") or 25),
        implicit_tls=bool(route.get("implicitTls")),
        username=route.get("authUsername") or "",
        has_password=secret.get("@type", "None") != "None",
        spf=note.group(1) if note else "",
        active=expr.get("else") == f"'{RELAY_ROUTE}'",
    )


async def set_relay(
    jmap: JmapClient,
    host: str,
    port: int,
    implicit_tls: bool,
    username: str,
    password: str | None,
    spf: str,
) -> None:
    """Create or change the relay route, and send outgoing mail through it.

    ``password`` None keeps the stored one; "" removes it. Stalwart keeps the password;
    Ailabox doesn't.
    """
    props: dict[str, Any] = {
        "host": host,
        "port": port,
        "protocol": "smtp",
        "implicitTls": implicit_tls,
        "allowInvalidCerts": False,
        "authUsername": username or None,
        "description": "Outgoing relay, set up in Ailabox" + (f" (SPF: {spf})" if spf else ""),
    }
    if password is not None:
        props["authSecret"] = (
            {"@type": "Value", "secret": password} if password else {"@type": "None"}
        )
    existing = await _relay_route(jmap)
    if existing is None:
        await _set(
            jmap,
            "MtaRoute",
            {"create": {"r": {"@type": "Relay", "name": RELAY_ROUTE, **props}}},
        )
    else:
        await _set(jmap, "MtaRoute", {"update": {existing["id"]: props}})
    await _route_remote_mail(jmap, RELAY_ROUTE)
    await reload_settings(jmap)


async def remove_relay(jmap: JmapClient) -> None:
    """Deliver outgoing mail directly again, and delete the relay route."""
    await _route_remote_mail(jmap, DIRECT_ROUTE)
    existing = await _relay_route(jmap)
    if existing is not None:
        await _set(jmap, "MtaRoute", {"destroy": [existing["id"]]})
    await reload_settings(jmap)


# --- CardDAV and CalDAV through the web proxy -------------------------------------------

DAV_LISTENER = "ailabox-dav"
DAV_PORT = 8081
# Only containers on Compose's internal network (IPv4 by default) can reach the port; it's
# not published.
PRIVATE_NETWORKS = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]


async def ensure_dav_listener(jmap: JmapClient) -> bool:
    """Add the HTTP listener the web proxy forwards CardDAV and CalDAV to.

    The proxy sends each client's address with the PROXY protocol, so Stalwart's login
    throttling and bans apply to the real client rather than to the proxy. Stalwart's
    main HTTP listener (used by Ailabox's API) is left as it is. Returns False if the
    listener exists already. Stalwart opens a new listener when it next starts.
    """
    listeners = await _get_all(jmap, "NetworkListener", ["name", "bind"])
    port = f":{DAV_PORT}"
    for item in listeners:
        # By name, or by port: a listener set up under an earlier name already serves it.
        binds = item.get("bind") or {}
        if item.get("name") == DAV_LISTENER or any(str(b).endswith(port) for b in binds):
            return False
    await _set(
        jmap,
        "NetworkListener",
        {
            "create": {
                "l": {
                    "name": DAV_LISTENER,
                    "bind": {f"[::]:{DAV_PORT}": True},
                    "protocol": "http",
                    "useTls": False,
                    "overrideProxyTrustedNetworks": {n: True for n in PRIVATE_NETWORKS},
                }
            }
        },
    )
    return True
