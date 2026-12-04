"""Finding mail server problems (ailabox/mail/server.py), with a fake Stalwart and log."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ailabox import stalwart
from ailabox.config import Settings
from ailabox.mail import server
from ailabox.stalwart import IpEntry, Listener


def settings(log_dir: str) -> Settings:
    return Settings(stalwart={"log_dir": log_dir})  # type: ignore[arg-type]


def fake(monkeypatch: pytest.MonkeyPatch, blocked: list[IpEntry], ports: list[int]) -> None:
    async def list_blocked(jmap: Any) -> list[IpEntry]:
        return blocked

    async def list_listeners(jmap: Any) -> list[Listener]:
        return [Listener(id=f"l{p}", name=f"p{p}", port=p, protocol="smtp", implicit_tls=False,
                         trusted_proxies=[]) for p in ports]  # fmt: skip

    monkeypatch.setattr(stalwart, "list_blocked", list_blocked)
    monkeypatch.setattr(stalwart, "list_listeners", list_listeners)


def ehlo(n: int, ip: str, domain: str = "mx.example.com") -> str:
    return (
        f'2026-12-04T10:00:{n:02d}Z INFO SMTP EHLO command (smtp.ehlo) listenerId = "smtp", '
        f'localPort = 25, remoteIp = {ip}, remotePort = 4{n:04d}, domain = "{domain}"'
    )


async def test_problems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake(
        monkeypatch,
        [
            IpEntry("b1", "172.18.0.1", "portScanning", "2026-12-04T04:26:45Z", None),
            IpEntry("b2", "66.211.184.184", "authFailure", "2026-12-04T05:00:00Z", None),
        ],
        [25, 465, 993],
    )
    lines = [ehlo(n, "::ffff:172.18.0.1") for n in range(8)] + [ehlo(9, "66.211.184.184")]
    lines.append(ehlo(10, "::ffff:172.18.0.1", "ailabox-check-ab.example.com"))  # our own tests
    # PROXY errors: one from hours ago (history, left out), one just now.
    for ago, ip in ((timedelta(hours=7), "10.0.0.6"), (timedelta(minutes=1), "10.0.0.5")):
        ts = (datetime.now(UTC) - ago).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(
            f'{ts} WARN Proxy protocol error (network.proxy-error) listenerId = "smtp", '
            f'localPort = 25, remoteIp = ::ffff:{ip}, reason = "invalid PROXY header"'
        )
    (tmp_path / "stalwart.log.2026-12-04").write_text("\n".join(lines) + "\n")

    found = await server.problems(None, settings(str(tmp_path)))  # type: ignore[arg-type]
    by_code = {p.code: p for p in found}
    assert set(by_code) == {"blocked_internal", "no_submission", "relayed_without_proxy",
                            "proxy_error"}  # fmt: skip
    assert by_code["blocked_internal"].ids == ["b1"]
    assert "port scanning" in by_code["blocked_internal"].message
    relayed = by_code["relayed_without_proxy"]
    assert (relayed.address, relayed.listener_id) == ("172.18.0.1", "l25")
    assert relayed.message.startswith("8 of the last 9 connections on port 25")
    assert [p.address for p in found if p.code == "proxy_error"] == ["10.0.0.5"]


async def test_healthy_and_no_logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake(monkeypatch, [], [25, 465, 587, 993])
    lines = [ehlo(n, f"66.211.184.{n + 1}") for n in range(10)]
    (tmp_path / "stalwart.log.2026-12-04").write_text("\n".join(lines) + "\n")
    assert await server.problems(None, settings(str(tmp_path))) == []  # type: ignore[arg-type]

    empty = tmp_path / "empty"
    empty.mkdir()
    found = await server.problems(None, settings(str(empty)))  # type: ignore[arg-type]
    assert [p.code for p in found] == ["no_logs"]
    assert await server.problems(None, settings("")) == []  # type: ignore[arg-type]
