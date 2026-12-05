"""Testing the mail server's ports, for Administration → Mail server.

Each port is tested twice:

- inside: straight to Stalwart's container, which shows whether Stalwart itself answers;
- outside: to the server's public host name, the way the internet reaches it (through a
  relay or router), which shows whether that path works, and, from the log, the address
  Stalwart saw the connection come from.

A test greets, asks for the server's capabilities and switches to TLS where the port
offers it, then hangs up: it never signs in and never sends mail.
"""

from __future__ import annotations

import asyncio
import ipaddress
import secrets
import socket
import ssl
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

from cryptography import x509

TIMEOUT = 10.0
# Networks that are never a mail sender's real address. Shared (100.64.0.0/10) is where
# Tailscale and carrier NAT live.
_SHARED = ipaddress.ip_network("100.64.0.0/10")


def is_internal(value: str) -> bool:
    """True for private, loopback, link-local and shared addresses and networks."""
    try:
        net = ipaddress.ip_network(value.strip("[]"), strict=False)
    except ValueError:
        return False
    addr = net.network_address
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or (isinstance(addr, ipaddress.IPv4Address) and addr in _SHARED)
    )


def in_networks(ip: str, networks: list[str]) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    for n in networks:
        try:
            if addr in ipaddress.ip_network(n, strict=False):
                return True
        except ValueError:
            continue
    return False


@dataclass
class Target:
    port: int
    name: str  # the listener's name
    protocol: str  # smtp, imap, pop3, manageSieve
    implicit_tls: bool
    trusted_proxies: list[str] = field(default_factory=list)


@dataclass
class Result:
    port: int
    name: str
    where: str  # "inside" or "outside"
    host: str
    ok: bool
    message: str
    seen_as: str | None = None
    elapsed_ms: int = 0
    cert_names: list[str] = field(default_factory=list)
    cert_expires: str | None = None
    ehlo: str | None = None  # the name the test greeted with (SMTP), to find it in the log


class CheckFailed(Exception):
    pass


class _Conn:
    """A line-oriented connection that may switch to TLS."""

    def __init__(self, sock: socket.socket):
        self.sock: socket.socket = sock
        self.buf = b""

    def send(self, data: bytes) -> None:
        self.sock.sendall(data)

    def line(self) -> str:
        while b"\n" not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                if not self.buf:
                    raise ConnectionResetError("closed")
                break
            self.buf += chunk
            if len(self.buf) > 64 * 1024:
                raise CheckFailed("The server sent an unexpectedly long line.")
        line, _, self.buf = self.buf.partition(b"\n")
        return line.decode("utf-8", "replace").rstrip("\r")

    def smtp_reply(self) -> tuple[int, list[str]]:
        lines = []
        while True:
            line = self.line()
            lines.append(line)
            if len(line) < 4 or line[3] != "-":
                break
        code = int(lines[-1][:3]) if lines[-1][:3].isdigit() else 0
        return code, lines


def _tls_context(verify_host: str | None) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if verify_host is None:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _cert_info(sock: ssl.SSLSocket, result: Result) -> None:
    der = sock.getpeercert(binary_form=True)
    if not der:
        return
    cert = x509.load_der_x509_certificate(der)
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        result.cert_names = san.value.get_values_for_type(x509.DNSName)[:10]
    except x509.ExtensionNotFound:
        pass
    result.cert_expires = cert.not_valid_after_utc.isoformat()


def _run(host: str, target: Target, where: str, verify: bool, proxy_from: str | None) -> Result:
    result = Result(port=target.port, name=target.name, where=where, host=host, ok=False,
                    message="")  # fmt: skip
    started = time.monotonic()
    verify_host = host if verify else None
    try:
        raw = socket.create_connection((host, target.port), timeout=TIMEOUT)
    except socket.gaierror:
        result.message = f"Can't find {host} in DNS."
        return result
    except ConnectionRefusedError:
        result.message = f"Connection refused: nothing listens on port {target.port} at {host}."
        return result
    except TimeoutError:
        result.message = (
            f"No answer from {host} on port {target.port}: a firewall may drop it, or the "
            "port isn't forwarded."
        )
        return result
    except OSError as e:
        result.message = f"Couldn't connect to {host} on port {target.port} ({e.strerror or e})."
        return result
    raw.settimeout(TIMEOUT)
    sock: socket.socket = raw
    try:
        mine = raw.getsockname()[0]
        if proxy_from is None and in_networks(mine, target.trusted_proxies):
            # Stalwart expects a PROXY header from this address: name a documentation
            # address as the client, as a relay would name the sender.
            proxy_from = "192.0.2.1"
        if proxy_from:
            raw.sendall(f"PROXY TCP4 {proxy_from} 192.0.2.2 40000 {target.port}\r\n".encode())
        if target.implicit_tls:
            sock = _tls_context(verify_host).wrap_socket(raw, server_hostname=host)
            _cert_info(sock, result)
        conn = _Conn(sock)
        if target.protocol == "smtp":
            _smtp(conn, target, host, verify_host, result)
        elif target.protocol == "imap":
            greeting = conn.line()
            if not greeting.startswith("* OK"):
                raise CheckFailed(f"Unexpected greeting: {greeting[:80]}")
            conn.send(b"a1 LOGOUT\r\n")
        elif target.protocol == "pop3":
            greeting = conn.line()
            if not greeting.startswith("+OK"):
                raise CheckFailed(f"Unexpected greeting: {greeting[:80]}")
            conn.send(b"QUIT\r\n")
        else:  # ManageSieve: capability lines, then OK
            for _ in range(50):
                if conn.line().startswith("OK"):
                    break
            conn.send(b"LOGOUT\r\n")
        result.ok = True
        result.message = "Answers" + (" and encrypts." if result.cert_expires else ".")
    except ConnectionResetError:
        result.message = (
            "Closed straight away, before any greeting. Usually: Stalwart has blocked the "
            "address it sees this connection come from, or it expects a PROXY header from "
            "that address (or doesn't, and got one), or nothing listens behind the port."
        )
    except TimeoutError:
        result.message = "Connected, but the server didn't answer."
    except ssl.SSLCertVerificationError as e:
        result.message = f"The certificate isn't valid for {host}: {e.verify_message}."
    except ssl.SSLError as e:
        result.message = (
            f"The TLS handshake failed ({e.reason or e}). If a relay sends a PROXY header on "
            "this port, Stalwart must trust the relay's address here."
        )
    except CheckFailed as e:
        result.message = str(e)
    except OSError as e:
        result.message = f"The connection failed ({e.strerror or e})."
    finally:
        try:
            sock.close()
        except OSError:
            pass
        result.elapsed_ms = int((time.monotonic() - started) * 1000)
    return result


def _smtp(conn: _Conn, target: Target, host: str, verify_host: str | None,
          result: Result) -> None:  # fmt: skip
    code, lines = conn.smtp_reply()
    if code != 220:
        raise CheckFailed(f"Unexpected greeting: {lines[-1][:80]}")
    result.ehlo = f"ailabox-check-{secrets.token_hex(4)}.example.com"
    conn.send(f"EHLO {result.ehlo}\r\n".encode())
    code, lines = conn.smtp_reply()
    if code != 250:
        raise CheckFailed(f"EHLO was refused: {lines[-1][:80]}")
    if not target.implicit_tls:
        if not any(x[4:].upper().startswith("STARTTLS") for x in lines):
            raise CheckFailed(
                "The server doesn't offer STARTTLS, so mail would travel unencrypted."
            )
        conn.send(b"STARTTLS\r\n")
        code, lines = conn.smtp_reply()
        if code != 220:
            raise CheckFailed(f"STARTTLS was refused: {lines[-1][:80]}")
        tls = _tls_context(verify_host).wrap_socket(conn.sock, server_hostname=host)
        _cert_info(tls, result)
        conn.sock, conn.buf = tls, b""
        conn.send(f"EHLO {result.ehlo}\r\n".encode())
        conn.smtp_reply()
    conn.send(b"QUIT\r\n")


async def check_port(host: str, target: Target, where: str, verify: bool) -> Result:
    return await asyncio.to_thread(_run, host, target, where, verify, None)


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
