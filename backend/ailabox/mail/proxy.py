"""Fetch remote images on the reader's behalf.

Senders see Ailabox's server, not the reader. Only URLs that Ailabox itself signed for
this account are fetched, so the proxy can't be used as an open relay. Addresses that
resolve to private, loopback, link-local or otherwise internal ranges are refused at
every redirect, so a message can't use the proxy to reach internal services.

Residual risk: DNS can change between the check and the connection (rebinding). The
request goes out with no cookies or credentials, and only image responses are
returned, which limits what such an attack could read.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit

import httpx

MAX_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT = httpx.Timeout(10.0)
USER_AGENT = "Mozilla/5.0 (compatible; AilaboxImageProxy/1.0)"
ALLOWED_TYPES = (
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/bmp",
    "image/x-icon", "image/vnd.microsoft.icon",
)  # fmt: skip


class ProxyError(Exception):
    pass


@dataclass
class ProxiedImage:
    content: bytes
    content_type: str


def is_public(ip: str) -> bool:
    """Not private, loopback, link-local, shared or reserved: an address on the internet."""
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


async def _check_host(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ProxyError("unsupported URL")
    if parts.username or parts.password:
        raise ProxyError("credentials in URL")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            parts.hostname, port, type=socket.SOCK_STREAM
        )
    except socket.gaierror as e:
        raise ProxyError("host not found") from e
    if not infos or not all(is_public(str(info[4][0])) for info in infos):
        raise ProxyError("address not allowed")


async def one_click_unsubscribe(url: str, client: httpx.AsyncClient | None = None) -> int:
    """Unsubscribe as RFC 8058 describes: POST "List-Unsubscribe=One-Click" to the URL.

    The same address checks as the image proxy apply, so a message can't use this to
    reach internal services. Returns the HTTP status.
    """
    if not url.lower().startswith("https://"):
        raise ProxyError("one-click unsubscribe needs an https link")
    own = client is None
    http = client or httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
    try:
        for _ in range(MAX_REDIRECTS + 1):
            await _check_host(url)
            resp = await http.post(
                url,
                content=b"List-Unsubscribe=One-Click",
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": USER_AGENT,
                },
            )
            if resp.is_redirect and resp.headers.get("location"):
                url = urljoin(url, resp.headers["location"])
                continue
            return resp.status_code
        raise ProxyError("too many redirects")
    except httpx.HTTPError as e:
        raise ProxyError("request failed") from e
    finally:
        if own:
            await http.aclose()


async def fetch_image(url: str, client: httpx.AsyncClient | None = None) -> ProxiedImage:
    own = client is None
    http = client or httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
    try:
        for _ in range(MAX_REDIRECTS + 1):
            await _check_host(url)
            async with http.stream(
                "GET", url, headers={"User-Agent": USER_AGENT, "Accept": "image/*"}
            ) as resp:
                if resp.is_redirect:
                    location = resp.headers.get("location")
                    if not location:
                        raise ProxyError("redirect without location")
                    url = urljoin(url, location)
                    continue
                if resp.status_code != 200:
                    raise ProxyError(f"upstream status {resp.status_code}")
                ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                if ctype not in ALLOWED_TYPES:
                    raise ProxyError("not an image")
                length = resp.headers.get("content-length") or "0"
                declared = int(length) if length.isdigit() else 0
                if declared > MAX_BYTES:
                    raise ProxyError("image too large")
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        raise ProxyError("image too large")
                return ProxiedImage(bytes(body), ctype)
        raise ProxyError("too many redirects")
    except httpx.HTTPError as e:
        raise ProxyError("fetch failed") from e
    finally:
        if own:
            await http.aclose()


# --- Web Key Directory (draft-koch-openpgp-webkey-service) -------------------------------

WKD_MAX = 256 * 1024
_ZBASE32 = "ybndrfg8ejkmcpqxot1uwisza345h769"


def _zbase32(data: bytes) -> str:
    bits = "".join(f"{b:08b}" for b in data)
    bits += "0" * (-len(bits) % 5)
    return "".join(_ZBASE32[int(bits[i : i + 5], 2)] for i in range(0, len(bits), 5))


def wkd_urls(email: str) -> list[str]:
    """The advanced and direct WKD URLs for an address, in the order to try them."""
    local, _, domain = email.partition("@")
    domain = domain.lower().strip(".")
    digest = _zbase32(hashlib.sha1(local.lower().encode()).digest())  # noqa: S324 - WKD's hash
    query = "?l=" + quote(local, safe="")
    return [
        f"https://openpgpkey.{domain}/.well-known/openpgpkey/{domain}/hu/{digest}{query}",
        f"https://{domain}/.well-known/openpgpkey/hu/{digest}{query}",
    ]


async def fetch_wkd(email: str, client: httpx.AsyncClient | None = None) -> bytes | None:
    """Look up someone's public key in their domain's Web Key Directory.

    Only the recipient's own domain is asked, and the same address checks as the image
    proxy apply. Returns the binary key, or None if the domain doesn't publish one.
    """
    own = client is None
    http = client or httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
    try:
        for url in wkd_urls(email):
            try:
                for _ in range(MAX_REDIRECTS + 1):
                    await _check_host(url)
                    # Streamed, with a size cap: the other domain decides what it sends.
                    async with http.stream(
                        "GET", url, headers={"User-Agent": "Ailabox WKD client"}
                    ) as resp:
                        if resp.is_redirect and resp.headers.get("location"):
                            url = urljoin(url, resp.headers["location"])
                            continue
                        if resp.status_code != 200:
                            break
                        body = bytearray()
                        async for chunk in resp.aiter_bytes():
                            body.extend(chunk)
                            if len(body) > WKD_MAX:
                                break
                        if 0 < len(body) <= WKD_MAX:
                            return bytes(body)
                        break
            except (ProxyError, httpx.HTTPError):
                continue
        return None
    finally:
        if own:
            await http.aclose()
