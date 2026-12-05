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


async def set_account_password(jmap: JmapClient, account_id: str, password: str) -> None:
    """Change the password mail apps sign in with. Other credentials are left alone."""
    admin = await admin_account_id(jmap)
    result = await jmap.call(
        "x:Account/get",
        {"accountId": admin, "ids": [account_id], "properties": ["credentials"]},
        ADMIN_USING,
    )
    if not result.get("list"):
        raise JmapError("notFound", "The Stalwart account no longer exists.", "x:Account/get")
    credentials = result["list"][0].get("credentials") or {}
    key = next((k for k, c in credentials.items() if c.get("@type") == "Password"), None)
    if key is None:  # no password yet: add one
        key = str(max((int(k) for k in credentials if k.isdigit()), default=-1) + 1)
        patch: dict[str, Any] = {f"credentials/{key}": {"@type": "Password", "secret": password}}
    else:
        patch = {f"credentials/{key}/secret": password}
    await _set(jmap, "Account", {"update": {account_id: patch}})


async def delete_account(jmap: JmapClient, account_id: str) -> None:
    """Delete a Stalwart account and all its mail. There's no undo."""
    await _set(jmap, "Account", {"destroy": [account_id]})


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


# --- certificates (Let's Encrypt through Cloudflare DNS) ------------------------------------

CERT_DNS_SERVER = "ailabox-cloudflare"
CERT_ACME_PROVIDER = "ailabox-letsencrypt"
LETS_ENCRYPT = "https://acme-v02.api.letsencrypt.org/directory"
# Stalwart needs at least one record type published once it manages a domain's DNS. Only
# the TLS reporting record (_smtp._tls) is: harmless, and nothing else in the zone (MX,
# SPF, DMARC...) is ever touched.
CERT_PUBLISH = {
    "dkim": False, "spf": False, "mx": False, "dmarc": False, "srv": False,
    "mtaSts": False, "tlsRpt": True, "caa": False, "autoConfig": False,
    "autoConfigLegacy": False, "autoDiscover": False,
}  # fmt: skip


@dataclass
class CertificateInfo:
    names: list[str]
    issuer: str
    not_after: str | None


@dataclass
class CertificateStatus:
    automatic: bool  # the domain gets certificates from Let's Encrypt
    has_token: bool  # a Cloudflare DNS server is set up
    certificates: list[CertificateInfo]  # installed ones that cover this domain
    problem: str | None = None  # why the last attempt to get one failed
    next_try: str | None = None  # when it will try again


def _covers(names: list[str], domain: str) -> bool:
    return any(n == domain or n.endswith("." + domain) for n in names)


async def certificate_status(jmap: JmapClient, domain_id: str) -> CertificateStatus:
    domains = await _get_all(jmap, "Domain", ["name", "certificateManagement"])
    domain = next((d for d in domains if d["id"] == domain_id), None)
    if domain is None:
        raise JmapError("notFound", "No such domain.", "x:Domain/get")
    servers = await _get_all(jmap, "DnsServer", ["description"])
    certs = await _get_all(
        jmap, "Certificate", ["subjectAlternativeNames", "issuer", "notValidAfter"]
    )
    found: list[CertificateInfo] = []
    for c in certs:
        sans = c.get("subjectAlternativeNames") or []
        names = sorted(sans if isinstance(sans, list) else [k for k, v in sans.items() if v])
        if _covers(names, domain["name"]):
            found.append(CertificateInfo(names, str(c.get("issuer") or ""), c.get("notValidAfter")))
    automatic = (domain.get("certificateManagement") or {}).get("@type") == "Automatic"
    problem = next_try = None
    if automatic:
        # Stalwart runs each order as a task; a failed one says why, and retries later.
        for task in await _get_all(jmap, "Task"):
            if task.get("@type") != "AcmeRenewal" or task.get("domainId") != domain_id:
                continue
            state = task.get("status") or {}
            reason = state.get("failureReason")
            if reason:
                problem = _readable_acme_error(str(reason))
                next_try = state.get("due") or task.get("due")
    return CertificateStatus(
        automatic=automatic,
        has_token=any(s.get("description") == CERT_DNS_SERVER for s in servers),
        certificates=found,
        problem=problem,
        next_try=next_try,
    )


def _readable_acme_error(reason: str) -> str:
    """Stalwart's failure text, with a hint for the common Cloudflare token mistakes."""
    lowered = reason.lower()
    if "authorization header" in lowered or "invalid api token" in lowered or "10000" in reason:
        return (
            "Cloudflare didn't accept the token. Use an API Token (My Profile → API Tokens → "
            "Create Token, with Zone → DNS → Edit), not the Global API Key, and check it was "
            f"copied whole. Cloudflare said: {reason[:300]}"
        )
    return reason[:500]


async def enable_certificates(
    jmap: JmapClient, domain_id: str, cloudflare_token: str | None, contact: str
) -> None:
    """Get (and keep renewing) a Let's Encrypt certificate for the domain and its subdomains.

    Uses the DNS challenge through Cloudflare, so no port needs to be open. A token of
    None keeps the one already saved.
    """
    servers = await _get_all(jmap, "DnsServer", ["description"])
    server = next((s for s in servers if s.get("description") == CERT_DNS_SERVER), None)
    secret = {"@type": "Value", "secret": cloudflare_token} if cloudflare_token else None
    if server is None:
        if secret is None:
            raise JmapError("invalidProperties", "Enter a Cloudflare API token.", "x:DnsServer/set")
        made = await _set(
            jmap, "DnsServer",
            {"create": {"d": {"@type": "Cloudflare", "description": CERT_DNS_SERVER,
                              "secret": secret}}},
        )  # fmt: skip
        server_id = made["created"]["d"]["id"]
    else:
        server_id = server["id"]
        if secret is not None:
            await _set(jmap, "DnsServer", {"update": {server_id: {"secret": secret}}})
    providers = await _get_all(jmap, "AcmeProvider", ["description"])
    provider = next((p for p in providers if p.get("description") == CERT_ACME_PROVIDER), None)
    if provider is None:
        made = await _set(
            jmap, "AcmeProvider",
            {"create": {"a": {"description": CERT_ACME_PROVIDER, "contact": {contact: True},
                              "directory": LETS_ENCRYPT, "challengeType": "Dns01"}}},
        )  # fmt: skip
        provider_id = made["created"]["a"]["id"]
    else:
        provider_id = provider["id"]
    await _set(
        jmap, "Domain",
        {"update": {domain_id: {
            "dnsManagement": {"@type": "Automatic", "dnsServerId": server_id,
                              "publishRecords": CERT_PUBLISH},
            "certificateManagement": {"@type": "Automatic", "acmeProviderId": provider_id},
        }}},
    )  # fmt: skip


async def disable_certificates(jmap: JmapClient, domain_id: str) -> None:
    """Stop getting certificates for the domain (installed ones stay until they expire)."""
    await _set(
        jmap, "Domain",
        {"update": {domain_id: {"certificateManagement": {"@type": "Manual"},
                                "dnsManagement": {"@type": "Manual"}}}},
    )  # fmt: skip


# --- blocked and allowed addresses, ban rules ------------------------------------------
#
# Stalwart bans addresses by itself (auto-ban): too many failed logins, rejected
# recipients, timed-out SMTP sessions or unparsable input in a day, and the address is
# refused on every port, before any greeting. Bans last forever unless a ban period is set.


@dataclass
class IpEntry:
    id: str
    address: str  # an address or a network, e.g. 203.0.113.0/24
    reason: str | None
    created_at: str | None
    expires_at: str | None


def _ip_entry(item: dict[str, Any]) -> IpEntry:
    return IpEntry(
        id=str(item["id"]),
        address=str(item.get("address", "")),
        reason=item.get("reason"),
        created_at=item.get("createdAt"),
        expires_at=item.get("expiresAt"),
    )


async def _action(jmap: JmapClient, action: str) -> None:
    await _set(jmap, "Action", {"create": {"a": {"@type": action}}})


async def list_blocked(jmap: JmapClient) -> list[IpEntry]:
    return [_ip_entry(i) for i in await _get_all(jmap, "BlockedIp")]


async def block(jmap: JmapClient, address: str, expires_at: str | None = None) -> str:
    """Refuse connections from an address or network."""
    made = await _set(
        jmap,
        "BlockedIp",
        {"create": {"b": {"address": address, "reason": "manual", "expiresAt": expires_at}}},
    )
    await _action(jmap, "ReloadBlockedIps")
    return str(made["created"]["b"]["id"])


async def unblock(jmap: JmapClient, ids: list[str]) -> None:
    await _set(jmap, "BlockedIp", {"destroy": ids})
    await _action(jmap, "ReloadBlockedIps")


async def list_allowed(jmap: JmapClient) -> list[IpEntry]:
    return [_ip_entry(i) for i in await _get_all(jmap, "AllowedIp")]


async def allow(
    jmap: JmapClient, address: str, reason: str | None = None, expires_at: str | None = None
) -> str:
    """Never ban an address or network."""
    made = await _set(
        jmap,
        "AllowedIp",
        {"create": {"a": {"address": address, "reason": reason, "expiresAt": expires_at}}},
    )
    await reload_settings(jmap)
    return str(made["created"]["a"]["id"])


async def disallow(jmap: JmapClient, ids: list[str]) -> None:
    await _set(jmap, "AllowedIp", {"destroy": ids})
    await reload_settings(jmap)


# Ban categories: Stalwart's Security fields are {name}BanRate ({count, period in ms},
# or null for never) and {name}BanPeriod (ms, or null for forever).
BAN_KINDS = ("auth", "abuse", "loiter", "scan")


async def ban_rules(jmap: JmapClient) -> dict[str, dict[str, Any]]:
    """{kind: {"count": n | None, "per_ms": ms | None, "ban_ms": ms | None}}."""
    admin = await admin_account_id(jmap)
    result = await jmap.call(
        "x:Security/get", {"accountId": admin, "ids": ["singleton"]}, ADMIN_USING
    )
    sec = (result.get("list") or [{}])[0]
    rules = {}
    for kind in BAN_KINDS:
        rate = sec.get(f"{kind}BanRate") or {}
        rules[kind] = {
            "count": rate.get("count"),
            "per_ms": rate.get("period"),
            "ban_ms": sec.get(f"{kind}BanPeriod"),
        }
    return rules


async def set_ban_rules(jmap: JmapClient, rules: dict[str, dict[str, Any]]) -> None:
    patch: dict[str, Any] = {}
    for kind, rule in rules.items():
        if kind not in BAN_KINDS:
            raise ValueError(kind)
        count, per = rule.get("count"), rule.get("per_ms")
        patch[f"{kind}BanRate"] = {"count": count, "period": per} if count and per else None
        patch[f"{kind}BanPeriod"] = rule.get("ban_ms") or None
    await _set(jmap, "Security", {"update": {"singleton": patch}})
    await reload_settings(jmap)


# --- listeners and PROXY trust ----------------------------------------------------------
#
# A relay in front of the mail server (nginx stream, HAProxy) opens its own connections,
# so without the PROXY protocol Stalwart sees the relay's address instead of the
# sender's: SPF and DMARC are checked against the wrong address, and one ban on it shuts
# out everyone. With `proxy_protocol on` in the relay and the relay's address trusted on
# the listener, Stalwart reads the sender's address from the PROXY header. A trusted
# address must send the header on that port; any other address must not.


@dataclass
class Listener:
    id: str
    name: str
    port: int | None
    protocol: str
    implicit_tls: bool
    trusted_proxies: list[str]  # this listener's own list; empty means the global one


def _port(binds: dict[str, Any]) -> int | None:
    for bind in binds or {}:
        tail = str(bind).rsplit(":", 1)[-1]
        if tail.isdigit():
            return int(tail)
    return None


async def list_listeners(jmap: JmapClient) -> list[Listener]:
    items = await _get_all(jmap, "NetworkListener")
    return sorted(
        (
            Listener(
                id=str(i["id"]),
                name=str(i.get("name", "")),
                port=_port(i.get("bind") or {}),
                protocol=str(i.get("protocol", "")),
                implicit_tls=bool(i.get("implicitTls")),
                trusted_proxies=sorted(i.get("overrideProxyTrustedNetworks") or {}),
            )
            for i in items
        ),
        key=lambda x: (x.port or 0, x.name),
    )


async def global_trusted_proxies(jmap: JmapClient) -> list[str]:
    return sorted(await _system_setting(jmap, "proxyTrustedNetworks") or {})


async def set_listener_proxies(jmap: JmapClient, listener_id: str, networks: list[str]) -> None:
    """Trust PROXY headers from these addresses on one listener. Stalwart applies it when
    it next starts."""
    await _set(
        jmap,
        "NetworkListener",
        {"update": {listener_id: {"overrideProxyTrustedNetworks": {n: True for n in networks}}}},
    )


SUBMISSION_PORT = 587


async def ensure_submission_listener(jmap: JmapClient) -> bool:
    """Add mail submission with STARTTLS on 587 (Stalwart's first setup has 465 only, and
    Ailabox's Compose file publishes 587). It trusts the same relays as port 25. Returns
    False if there is one already. Stalwart opens it when it next starts."""
    listeners = await list_listeners(jmap)
    if any(x.port == SUBMISSION_PORT for x in listeners):
        return False
    smtp = next((x for x in listeners if x.port == 25), None)
    await _set(
        jmap,
        "NetworkListener",
        {
            "create": {
                "l": {
                    "name": "submission",
                    "bind": {f"[::]:{SUBMISSION_PORT}": True},
                    "protocol": "smtp",
                    "useTls": True,
                    "implicitTls": False,
                    "overrideProxyTrustedNetworks": {
                        n: True for n in (smtp.trusted_proxies if smtp else [])
                    },
                }
            }
        },
    )
    return True
