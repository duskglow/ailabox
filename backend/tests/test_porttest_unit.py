"""The mail server's port tests (ailabox/mail/porttest.py) against small local servers."""

from __future__ import annotations

import socket
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from ailabox.mail import porttest
from ailabox.mail.porttest import Target, is_internal


@contextmanager
def server(handle: Callable[[socket.socket, list[str]], None]) -> Iterator[tuple[int, list[str]]]:
    """A one-connection TCP server on localhost; handle() gets the socket and a log."""
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    got: list[str] = []

    def run() -> None:
        conn, _ = listener.accept()
        with conn:
            conn.settimeout(5)
            try:
                handle(conn, got)
            except OSError:
                pass

    t = threading.Thread(target=run, daemon=True)
    t.start()
    try:
        yield port, got
    finally:
        t.join(5)
        listener.close()


def lines(conn: socket.socket) -> Iterator[str]:
    buf = b""
    while True:
        while b"\n" not in buf:
            chunk = conn.recv(4096)
            if not chunk:
                return
            buf += chunk
        line, _, buf = buf.partition(b"\n")
        yield line.decode().rstrip("\r")


def smtp_without_starttls(conn: socket.socket, got: list[str]) -> None:
    conn.sendall(b"220 mx.example.com ESMTP\r\n")
    for line in lines(conn):
        got.append(line)
        if line.startswith("EHLO"):
            conn.sendall(b"250-mx.example.com\r\n250 SIZE 1000\r\n")
        elif line == "QUIT":
            conn.sendall(b"221 bye\r\n")
            return


def smtp(port: int, **kw: object) -> Target:
    return Target(port=port, name="smtp", protocol="smtp", implicit_tls=False, **kw)  # type: ignore[arg-type]


def test_no_starttls_is_reported() -> None:
    with server(smtp_without_starttls) as (port, got):
        r = porttest._run("127.0.0.1", smtp(port), "inside", False, None)
    assert not r.ok and "doesn't offer STARTTLS" in r.message
    assert got[0].startswith("EHLO ailabox-check-") and got[0].endswith(".example.com")
    assert r.ehlo and got[0] == f"EHLO {r.ehlo}"


def test_closed_straight_away() -> None:
    with server(lambda conn, got: None) as (port, _):
        r = porttest._run("127.0.0.1", smtp(port), "inside", False, None)
    assert not r.ok and r.message.startswith("Closed straight away")


def test_nothing_listening() -> None:
    s = socket.create_server(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    r = porttest._run("127.0.0.1", smtp(port), "inside", False, None)
    assert not r.ok and "nothing listens" in r.message


def test_proxy_header_only_where_trusted() -> None:
    def imap(conn: socket.socket, got: list[str]) -> None:
        conn.sendall(b"* OK ready\r\n")
        data = b""
        while b"LOGOUT" not in data:
            chunk = conn.recv(200)
            if not chunk:
                break
            data += chunk
        got.append(data.decode())

    target = Target(port=0, name="imap", protocol="imap", implicit_tls=False)
    with server(imap) as (port, got):
        target.port = port
        target.trusted_proxies = ["127.0.0.0/8"]
        r = porttest._run("127.0.0.1", target, "inside", False, None)
    assert r.ok, r.message
    assert got[0] == f"PROXY TCP4 192.0.2.1 192.0.2.2 40000 {port}\r\na1 LOGOUT\r\n"

    with server(imap) as (port, got):
        target.port = port
        target.trusted_proxies = ["10.0.0.0/8"]
        r = porttest._run("127.0.0.1", target, "inside", False, None)
    assert r.ok, r.message
    assert not got[0].startswith("PROXY")


def test_internal_addresses() -> None:
    for internal in ("172.18.0.1", "::ffff:172.18.0.1", "10.0.0.0/8", "127.0.0.1", "100.115.67.28",
                     "fd7a:115c:a1e0::1", "fe80::1"):  # fmt: skip
        assert is_internal(internal), internal
    for public in ("66.211.184.184", "8.8.8.8", "2606:4700::1111", "not an address"):
        assert not is_internal(public), public
    assert porttest.in_networks("::ffff:172.18.0.1", ["172.18.0.1"])
    assert not porttest.in_networks("172.18.0.2", ["172.18.0.1", "bogus"])
