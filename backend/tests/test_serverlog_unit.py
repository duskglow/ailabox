"""Reading Stalwart's log files (ailabox/mail/serverlog.py). Invented log lines only."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ailabox.mail import serverlog
from ailabox.mail.serverlog import Filters, parse_fields, parse_line

EHLO = (
    '{ts} INFO SMTP EHLO command (smtp.ehlo) listenerId = "smtp", localPort = 25, '
    'remoteIp = {ip}, remotePort = 40000, domain = "{domain}"'
)


def ehlo(ts: str, ip: str = "203.0.113.9", domain: str = "mx.example.com") -> str:
    return EHLO.format(ts=ts, ip=ip, domain=domain)


def test_parse_line() -> None:
    e = parse_line(
        '2026-12-04T12:15:12Z INFO IPREV check passed (smtp.iprev-pass) listenerId = "smtp", '
        'localPort = 25, remoteIp = ::ffff:172.18.0.1, domain = "mta.example.net", '
        'result = IPREV check passed (iprev.pass) { details = ["a.", "b."] }, elapsed = 5ms'
    )
    assert (e.ts, e.level, e.event, e.text) == (
        "2026-12-04T12:15:12Z", "info", "smtp.iprev-pass", "IPREV check passed",
    )  # fmt: skip
    assert e.fields["remoteIp"] == "::ffff:172.18.0.1"
    assert e.fields["domain"] == "mta.example.net"
    assert e.fields["result"] == 'IPREV check passed (iprev.pass) { details = ["a.", "b."] }'
    assert e.fields["elapsed"] == "5ms"
    assert serverlog.plain_ip(e.fields["remoteIp"]) == "172.18.0.1"


def test_parse_quoted_and_odd_lines() -> None:
    assert parse_fields('from = "a, \\"b\\"", to = x@example.com') == {
        "from": 'a, "b"',
        "to": "x@example.com",
    }
    e = parse_line("not a log line at all")
    assert (e.event, e.text) == ("", "not a log line at all")
    assert parse_line("2026-12-04T00:00:00Z WARN Starting (server.startup)").fields == {}


def write(directory: Path, day: str, lines: list[str]) -> None:
    (directory / f"stalwart.log.{day}").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_reads_newest_first_across_files_and_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serverlog, "BLOCK", 100)  # many blocks per file
    write(tmp_path, "2026-12-03", [ehlo(f"2026-12-03T10:00:{s:02d}Z") for s in range(30)])
    write(tmp_path, "2026-12-04", [ehlo(f"2026-12-04T10:00:{s:02d}Z") for s in range(30)])
    (tmp_path / "unrelated.txt").write_text("x")
    seen: list[str] = []
    cursor = None
    for _ in range(10):
        page = serverlog.read(str(tmp_path), Filters(), limit=7, before=cursor)
        seen += [e.ts for e in page.entries]
        cursor = page.cursor
        if cursor is None:
            break
    assert len(seen) == 60 and len(set(seen)) == 60
    assert seen == sorted(seen, reverse=True)
    assert seen[0] == "2026-12-04T10:00:29Z" and seen[-1] == "2026-12-03T10:00:00Z"


def test_filters(tmp_path: Path) -> None:
    write(
        tmp_path,
        "2026-12-04",
        [
            ehlo("2026-12-04T10:00:00Z", ip="::ffff:172.18.0.1"),
            ehlo("2026-12-04T10:00:01Z", ip="198.51.100.4", domain="relay.example.org"),
            "2026-12-04T10:00:02Z WARN Proxy protocol error (network.proxy-error) "
            'listenerId = "smtp", localPort = 25, remoteIp = ::ffff:172.18.0.1, '
            'reason = "invalid header"',
            "2026-12-04T10:00:03Z DEBUG Something small (smtp.command) remoteIp = 198.51.100.4",
            "2026-12-04T10:00:04Z INFO Blocked (security.ip-blocked) remoteIp = 192.0.2.7",
        ],
    )

    def events(f: Filters) -> list[str]:
        return [e.ts[-3:-1] for e in serverlog.read(str(tmp_path), f).entries]

    assert events(Filters()) == ["04", "02", "01", "00"]  # debug left out
    assert events(Filters(level="debug")) == ["04", "03", "02", "01", "00"]
    assert events(Filters(level="warn")) == ["02"]
    assert events(Filters(ip="172.18.0.1")) == ["02", "00"]
    assert events(Filters(kind="security")) == ["04", "02"]
    assert events(Filters(text="RELAY.example")) == ["01"]


def test_scan_limit_stops_early(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(serverlog, "SCAN_LIMIT", 2000)
    write(tmp_path, "2026-12-04", [ehlo(f"2026-12-04T10:{m:02d}:00Z") for m in range(60)])
    page = serverlog.read(str(tmp_path), Filters(text="nothing matches this"))
    assert page.entries == [] and not page.scanned_all and page.cursor


def test_prune(tmp_path: Path) -> None:
    for day in ("2026-11-01", "2026-11-20", "2026-12-04"):
        write(tmp_path, day, [ehlo(f"{day}T00:00:00Z")])
    (tmp_path / "keep.me").write_text("x")
    now = datetime(2026, 12, 4, 12, tzinfo=UTC)
    assert serverlog.prune(str(tmp_path), 14, now) == 1
    assert serverlog.prune(str(tmp_path), 0, now) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "keep.me", "stalwart.log.2026-11-20", "stalwart.log.2026-12-04",
    ]  # fmt: skip


def test_find_connection(tmp_path: Path) -> None:
    write(
        tmp_path,
        "2026-12-04",
        [
            ehlo("2026-12-04T09:00:00Z", domain="ailabox-check-1.example.com"),
            ehlo("2026-12-04T10:00:00Z", ip="::ffff:172.18.0.1", domain="ailabox-check-2.example.com"),
        ],
    )  # fmt: skip
    hit = serverlog.find_connection(
        str(tmp_path), 25, "2026-12-04T09:30:00Z", "ailabox-check-2.example.com"
    )
    assert hit == {"remote_ip": "172.18.0.1", "ts": "2026-12-04T10:00:00Z"}
    assert (
        serverlog.find_connection(
            str(tmp_path), 25, "2026-12-04T09:30:00Z", "ailabox-check-1.example.com"
        )
        is None
    )
    assert serverlog.read(str(tmp_path / "missing"), Filters()).entries == []
