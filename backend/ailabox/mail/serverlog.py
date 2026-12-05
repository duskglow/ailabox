"""Reading Stalwart's log files, for Administration → Mail server.

Stalwart's log tracer writes one file a day (``stalwart.log.2026-12-04``), one event per
line::

    2026-12-04T12:26:51Z INFO SMTP EHLO command (smtp.ehlo) listenerId = "smtp", \
localPort = 25, remoteIp = 66.211.184.184, domain = "mx.example.com"

Files are read backwards in blocks from the end, newest first, so a large day's log
isn't loaded whole. The logs hold addresses and IPs: only administrators see them.
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PREFIX = "stalwart.log."
_FILE_RE = re.compile(r"^stalwart\.log\.(\d{4}-\d{2}-\d{2})$")
_LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z) "
    r"(?P<level>ERROR|WARN|INFO|DEBUG|TRACE) "
    r"(?P<text>.*?) \((?P<event>[a-z0-9-]+(?:\.[a-z0-9-]+)+)\)(?: (?P<rest>.*))?$"
)
LEVELS = ("trace", "debug", "info", "warn", "error")
BLOCK = 64 * 1024
SCAN_LIMIT = 16 * 1024 * 1024  # bytes read per request at most
MAX_LINE = 8 * 1024
_FIELD_RE = re.compile(r"\s*([A-Za-z][A-Za-z0-9_]*) = ")

# Event name prefixes for the kinds of entry the log view offers.
KINDS: dict[str, tuple[str, ...]] = {
    "security": ("security.", "auth.", "network.proxy-error"),
    "connections": ("smtp.", "imap.", "pop3.", "manage-sieve.", "network.", "tls."),
    "delivery": ("delivery.", "queue.", "message-ingest.", "outgoing-report.", "dkim.", "spf."),
}


@dataclass
class Entry:
    ts: str
    level: str
    event: str
    text: str
    fields: dict[str, str] = field(default_factory=dict)
    raw: str = ""


def parse_fields(rest: str) -> dict[str, str]:
    """``a = 1, b = "x, y", c = {..}`` → {"a": "1", "b": "x, y", "c": "{..}"}."""
    fields: dict[str, str] = {}
    i, n = 0, len(rest)
    while i < n:
        m = _FIELD_RE.match(rest, i)
        if not m:
            break
        key, i = m.group(1), m.end()
        if i < n and rest[i] == '"':
            j, buf = i + 1, []
            while j < n and rest[j] != '"':
                if rest[j] == "\\" and j + 1 < n:
                    j += 1
                buf.append(rest[j])
                j += 1
            value, i = "".join(buf), j + 1
        else:
            depth, j = 0, i
            while j < n:
                c = rest[j]
                if c in "{[(":
                    depth += 1
                elif c in "}])":
                    depth -= 1
                elif c == "," and depth <= 0:
                    break
                j += 1
            value, i = rest[i:j].strip(), j
        fields[key] = value
        while i < n and rest[i] in ", ":
            i += 1
    return fields


def parse_line(line: str) -> Entry:
    m = _LINE_RE.match(line)
    if not m:
        return Entry(ts="", level="", event="", text=line, raw=line)
    return Entry(
        ts=m["ts"],
        level=m["level"].lower(),
        event=m["event"],
        text=m["text"],
        fields=parse_fields(m["rest"] or ""),
        raw=line,
    )


def plain_ip(value: str) -> str:
    """``::ffff:172.18.0.1`` → ``172.18.0.1``; anything else unchanged."""
    try:
        addr = ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        return value
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        return str(addr.ipv4_mapped)
    return str(addr)


def log_files(directory: str) -> list[Path]:
    """The day files, newest first."""
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return [Path(directory) / n for n in sorted((n for n in names if _FILE_RE.match(n)),
                                                reverse=True)]  # fmt: skip


def _lines_backwards(path: Path, end: int | None) -> Iterator[tuple[int, str]]:
    """(offset of the line's start, line) from ``end`` (or the end of the file) back."""
    with path.open("rb") as f:
        pos = f.seek(0, os.SEEK_END) if end is None else min(end, f.seek(0, os.SEEK_END))
        tail = b""
        while pos > 0:
            size = min(BLOCK, pos)
            pos -= size
            f.seek(pos)
            chunk = f.read(size) + tail
            lines = chunk.split(b"\n")
            tail = lines.pop(0)  # may be incomplete: wait for the block before
            offset = pos + len(tail) + 1
            starts = []
            for raw in lines:
                starts.append((offset, raw))
                offset += len(raw) + 1
            for start, raw in reversed(starts):
                if raw.strip():
                    yield start, raw[:MAX_LINE].decode("utf-8", "replace").rstrip("\r")
        if tail.strip():
            yield 0, tail[:MAX_LINE].decode("utf-8", "replace").rstrip("\r")


@dataclass
class Filters:
    level: str = "info"  # this level and above
    kind: str | None = None  # a key of KINDS
    ip: str | None = None
    text: str | None = None

    def match(self, e: Entry) -> bool:
        if e.level and LEVELS.index(e.level) < LEVELS.index(self.level):
            return False
        if self.kind and not e.event.startswith(KINDS[self.kind]):
            return False
        if self.ip:
            seen = e.fields.get("remoteIp")
            if seen is None or plain_ip(seen) != plain_ip(self.ip):
                return False
        return not (self.text and self.text.lower() not in e.raw.lower())


@dataclass
class Page:
    entries: list[Entry]
    cursor: str | None  # pass back as `before` for older entries; None at the start
    scanned_all: bool  # False if the scan limit stopped the search early


def read(directory: str, filters: Filters, limit: int = 200, before: str | None = None) -> Page:
    """Newest matching entries first. ``before`` is a cursor from an earlier page."""
    files = log_files(directory)
    start_file, start_offset = None, None
    if before:
        name, _, off = before.rpartition(":")
        if _FILE_RE.match(name) and off.isdigit():
            start_file, start_offset = name, int(off)
    entries: list[Entry] = []
    scanned = 0
    for path in files:
        if start_file and path.name > start_file:
            continue
        end = start_offset if start_file and path.name == start_file else None
        for offset, line in _lines_backwards(path, end):
            scanned += len(line) + 1
            entry = parse_line(line)
            if filters.match(entry):
                entries.append(entry)
                if len(entries) >= limit:
                    return Page(entries, f"{path.name}:{offset}", True)
            if scanned >= SCAN_LIMIT:
                return Page(entries, f"{path.name}:{offset}", False)
    return Page(entries, None, True)


def prune(directory: str, days: int, now: datetime | None = None) -> int:
    """Delete day files older than ``days`` days. Returns how many were deleted."""
    if days <= 0:
        return 0
    cutoff = ((now or datetime.now(UTC)) - timedelta(days=days)).date().isoformat()
    deleted = 0
    for path in log_files(directory):
        m = _FILE_RE.match(path.name)
        if m and m.group(1) < cutoff:
            try:
                path.unlink()
                deleted += 1
            except OSError:
                pass
    return deleted


def find_connection(directory: str, port: int, after: str, ehlo: str) -> dict[str, Any] | None:
    """The log entry for a test connection: its EHLO name, on this port, since ``after``.

    Used by the connection test to report the address Stalwart saw.
    """
    page = read(directory, Filters(level="info", text=ehlo), limit=20)
    for e in page.entries:
        if e.ts >= after and e.fields.get("localPort") == str(port):
            return {"remote_ip": plain_ip(e.fields.get("remoteIp", "")), "ts": e.ts}
    return None
