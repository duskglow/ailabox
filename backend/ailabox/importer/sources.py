"""Where imported mail comes from: an IMAP server, an mbox file or a Maildir.

Sources are synchronous (imaplib and the mailbox module are); the engine calls them in
a worker thread. Every source numbers each folder's messages with ascending ids
("uids") so an import can resume, and later pick up only new mail.
"""

from __future__ import annotations

import email.utils
import hashlib
import imaplib
import mailbox
import re
import ssl
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from ailabox.importer.folders import decode_mutf7, encode_mutf7, parse_list_line
from ailabox.safe import clean

Security = Literal["tls", "starttls", "none"]
# A search answer lists every matching message number on one line: about 1.5 MB for
# a folder of 200,000 messages, over imaplib's default limit of 1 MB.
imaplib._MAXLINE = 100_000_000  # type: ignore[attr-defined]
TIMEOUT = 60
HEADER_BATCH = 200
MAX_MESSAGE = 50 * 1024 * 1024
# Addresses that mean "this machine": inside a container, that's the container.
LOOPBACK = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}  # noqa: S104 - compared, not bound


class SourceError(Exception):
    """The source can't be reached or read; the message is shown to the user."""


@dataclass
class SourceFolder:
    name: str  # decoded, as shown
    flags: set[str]
    delimiter: str
    count: int | None = None


@dataclass
class Header:
    uid: int
    flags: set[str]  # lower-case IMAP flags, e.g. "\\seen"
    received: datetime | None
    size: int
    message_id: str | None  # without <>, or None
    deleted: bool = field(default=False)


class Source(Protocol):
    def folders(self) -> list[SourceFolder]: ...
    def open(self, folder: str) -> tuple[int, int]:
        """Select a folder; returns (validity, message count)."""
        ...

    def uids_after(self, last_uid: int) -> list[int]: ...
    def headers(self, uids: list[int]) -> list[Header]: ...
    def raw(self, uids: list[int]) -> dict[int, bytes]: ...
    def close(self) -> None: ...


MAX_KEY = 300  # import_seen.key


def message_key(message_id: str | None, raw: bytes | None = None) -> str:
    """The key that identifies one message across folders: its Message-ID, or its bytes.
    A Message-ID too long to store as it is (hostile or broken mail) is hashed."""
    if message_id:
        normal = normalise_message_id(message_id)
        if normal:
            key = "mid:" + normal
            if len(key) <= MAX_KEY:
                return key
            return "mih:" + hashlib.sha256(normal.encode("utf-8")).hexdigest()
    assert raw is not None
    return "sha:" + hashlib.sha256(raw).hexdigest()


def normalise_message_id(value: str) -> str:
    return clean(value, 100_000).strip().strip("<>").strip().lower()


_MSGID_RE = re.compile(rb"^message-id:\s*(.+?)\s*$", re.I | re.M)


def _message_id_from_header(block: bytes) -> str | None:
    unfolded = re.sub(rb"\r?\n[ \t]+", b" ", block)
    m = _MSGID_RE.search(unfolded)
    if not m:
        return None
    value = m.group(1).decode("ascii", "replace")
    found = re.search(r"<([^>]+)>", value)
    return (found.group(1) if found else value).strip() or None


# --- IMAP --------------------------------------------------------------------------------

_META_RE = {
    "uid": re.compile(rb"UID (\d+)"),
    "flags": re.compile(rb"FLAGS \(([^)]*)\)"),
    "size": re.compile(rb"RFC822\.SIZE (\d+)"),
}


@dataclass
class ImapSettings:
    host: str
    port: int
    security: Security
    verify_tls: bool
    username: str
    password: str


class ImapSource:
    """An IMAP account, read-only (messages are fetched with BODY.PEEK, never changed)."""

    def __init__(self, s: ImapSettings):
        self.s = s
        self.conn: imaplib.IMAP4 | None = None
        self.folder: str | None = None

    def _context(self) -> ssl.SSLContext:
        ctx = ssl.create_default_context()
        if not self.s.verify_tls:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def connect(self) -> None:
        try:
            if self.s.security == "tls":
                conn: imaplib.IMAP4 = imaplib.IMAP4_SSL(
                    self.s.host, self.s.port, ssl_context=self._context(), timeout=TIMEOUT
                )
            else:
                conn = imaplib.IMAP4(self.s.host, self.s.port, timeout=TIMEOUT)
                if self.s.security == "starttls":
                    conn.starttls(ssl_context=self._context())
            conn.login(self.s.username, self.s.password)
        except imaplib.IMAP4.error as e:
            raise SourceError(f"The server refused the login: {_text(e)}") from e
        except ssl.SSLCertVerificationError as e:
            raise SourceError(
                "The server's certificate isn't trusted. For Proton Mail Bridge, turn off "
                "certificate checking."
            ) from e
        except (OSError, ssl.SSLError) as e:
            hint = ""
            if self.s.host.strip("[]").lower() in LOOPBACK:
                hint = (
                    " Ailabox runs in its own container, where this address means the "
                    "container itself, not your server or the computer running Bridge. "
                    "Use that computer's address on your network; see the migration guide "
                    "for making Bridge reachable."
                )
            raise SourceError(f"Can't connect to {self.s.host}:{self.s.port}: {e}.{hint}") from e
        self.conn = conn

    def _c(self) -> imaplib.IMAP4:
        if self.conn is None:
            self.connect()
        assert self.conn is not None
        return self.conn

    def _ok(self, typ: str, data: Sequence[Any], what: str) -> list[Any]:
        if typ != "OK":
            raise SourceError(f"{what} failed: {_text(list(data))}")
        return list(data)

    def folders(self) -> list[SourceFolder]:
        c = self._c()
        typ, listed = c.list()
        data = self._ok(typ, listed, "Listing folders")
        out = []
        for item in data:
            line = item.decode("utf-8", "replace") if isinstance(item, bytes) else ""
            if isinstance(item, tuple):  # name sent as a literal
                line = item[0].decode("utf-8", "replace").rsplit("{", 1)[0] + (
                    '"' + item[1].decode("utf-8", "replace").replace('"', '\\"') + '"'
                )
            parsed = parse_list_line(line)
            if parsed is None:
                continue
            flags, delim, raw_name = parsed
            folder = SourceFolder(decode_mutf7(raw_name), flags, delim)
            if "\\noselect" not in flags and "\\nonexistent" not in flags:
                typ, status = c.status(_quote(raw_name), "(MESSAGES)")
                if typ == "OK" and status and isinstance(status[0], bytes):
                    m = re.search(rb"MESSAGES (\d+)", status[0])
                    folder.count = int(m.group(1)) if m else None
            out.append(folder)
        return out

    def open(self, folder: str) -> tuple[int, int]:
        c = self._c()
        typ, data = c.select(_quote(encode_mutf7(folder)), readonly=True)
        data = self._ok(typ, data, f"Opening {folder}")
        first = data[0] if data else None
        count = int(first) if isinstance(first, bytes) and first.strip() else 0
        raw_validity = c.untagged_responses.get("UIDVALIDITY", [b"0"])[-1]
        validity = int(raw_validity) if isinstance(raw_validity, bytes) else 0
        self.folder = folder
        return validity, count

    def folder_size(self, folder: str) -> tuple[int, int]:
        """(messages, total bytes) in a folder, from the sizes the server reports; no
        message is downloaded."""
        _, count = self.open(folder)
        if count == 0:
            return 0, 0
        typ, data = self._c().fetch("1:*", "(RFC822.SIZE)")
        self._ok(typ, data, f"Measuring {folder}")
        sizes = [
            int(m.group(1))
            for item in data
            if isinstance(item, bytes) and (m := _META_RE["size"].search(item))
        ]
        return len(sizes), sum(sizes)

    def uids_after(self, last_uid: int) -> list[int]:
        c = self._c()
        typ, data = c.uid("SEARCH", "UID", f"{last_uid + 1}:*")
        if typ != "OK" and "no such message" in _text(list(data)).lower():
            return []  # Proton Mail Bridge's answer when there's nothing to find
        self._ok(typ, data, "Searching")
        uids = [int(u) for u in (data[0] or b"").split()]
        return sorted(u for u in uids if u > last_uid)  # "n:*" includes the last if none newer

    def headers(self, uids: list[int]) -> list[Header]:
        out: list[Header] = []
        for i in range(0, len(uids), HEADER_BATCH):
            chunk = uids[i : i + HEADER_BATCH]
            typ, data = self._c().uid(
                "FETCH",
                ",".join(map(str, chunk)),
                "(UID FLAGS INTERNALDATE RFC822.SIZE BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])",
            )
            self._ok(typ, data, "Reading message headers")
            for item in data:
                if not isinstance(item, tuple):
                    continue
                meta, block = item[0], item[1]
                uid = _META_RE["uid"].search(meta)
                if not uid:
                    continue
                flags_m = _META_RE["flags"].search(meta)
                size_m = _META_RE["size"].search(meta)
                flags = {f.lower() for f in (flags_m.group(1).decode().split() if flags_m else [])}
                when = imaplib.Internaldate2tuple(meta)
                out.append(
                    Header(
                        uid=int(uid.group(1)),
                        flags=flags,
                        received=datetime.fromtimestamp(time.mktime(when), UTC) if when else None,
                        size=int(size_m.group(1)) if size_m else 0,
                        message_id=_message_id_from_header(block),
                        deleted="\\deleted" in flags,
                    )
                )
        return out

    def raw(self, uids: list[int]) -> dict[int, bytes]:
        typ, data = self._c().uid("FETCH", ",".join(map(str, uids)), "(UID BODY.PEEK[])")
        self._ok(typ, data, "Reading messages")
        out: dict[int, bytes] = {}
        for item in data:
            if isinstance(item, tuple):
                uid = _META_RE["uid"].search(item[0])
                if uid:
                    out[int(uid.group(1))] = item[1]
        return out

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.logout()
            except (TimeoutError, imaplib.IMAP4.error, OSError):
                pass
            self.conn = None


def _quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _text(e: object) -> str:
    if isinstance(e, list):
        e = b" ".join(x for x in e if isinstance(x, bytes))
    if isinstance(e, bytes):
        return e.decode("utf-8", "replace")
    return str(e)


# --- files -------------------------------------------------------------------------------


class _FileSource:
    """Shared by mbox and Maildir: messages numbered 1.. in file order."""

    def __init__(self) -> None:
        self.box: mailbox.Mailbox | None = None
        self.keys: list[str] = []

    def _open_box(self, folder: str) -> mailbox.Mailbox:
        raise NotImplementedError

    def open(self, folder: str) -> tuple[int, int]:
        self.box = self._open_box(folder)
        self.keys = (
            sorted(self.box.keys(), key=_natural)
            if isinstance(self.box, mailbox.Maildir)
            else list(self.box.keys())
        )
        return 1, len(self.keys)

    def uids_after(self, last_uid: int) -> list[int]:
        return list(range(last_uid + 1, len(self.keys) + 1))

    def _message(self, uid: int) -> mailbox.Message:
        assert self.box is not None
        return self.box.get_message(self.keys[uid - 1])

    def headers(self, uids: list[int]) -> list[Header]:
        out = []
        for uid in uids:
            msg = self._message(uid)
            raw_id = msg.get("Message-ID")  # may be a Header object for 8-bit values
            found = re.search(r"<([^>]+)>", str(raw_id) if raw_id is not None else "")
            flags = _file_flags(msg)
            out.append(
                Header(
                    uid=uid,
                    flags=flags,
                    received=_file_date(msg),
                    size=len(msg.as_bytes()),
                    message_id=(found.group(1) if found else (raw_id or "").strip()) or None,
                    deleted="\\deleted" in flags,
                )
            )
        return out

    def raw(self, uids: list[int]) -> dict[int, bytes]:
        out = {}
        for uid in uids:
            assert self.box is not None
            out[uid] = self.box.get_bytes(self.keys[uid - 1])
        return out

    def close(self) -> None:
        if self.box is not None:
            self.box.close()
            self.box = None


class MboxSource(_FileSource):
    """One mbox file, imported into one folder (named after the file)."""

    def __init__(self, path: Path):
        super().__init__()
        if not path.is_file():
            raise SourceError(f"{path} is not a file.")
        self.path = path

    def folders(self) -> list[SourceFolder]:
        box = mailbox.mbox(self.path, create=False)
        try:
            return [SourceFolder(self.path.stem, set(), "/", len(box))]
        finally:
            box.close()

    def _open_box(self, folder: str) -> mailbox.Mailbox:
        return mailbox.mbox(self.path, create=False)


class MaildirSource(_FileSource):
    """A Maildir (Maildir++ subfolders included). The top level is the inbox."""

    def __init__(self, path: Path):
        super().__init__()
        if not (path / "cur").is_dir():
            raise SourceError(f"{path} is not a Maildir (it has no cur/ folder).")
        self.path = path

    def folders(self) -> list[SourceFolder]:
        root = mailbox.Maildir(self.path, create=False)
        out = [SourceFolder("INBOX", set(), "/", len(root))]
        for name in root.list_folders():
            sub = root.get_folder(name)
            out.append(SourceFolder(name.replace(".", "/"), set(), "/", len(sub)))
        return out

    def _open_box(self, folder: str) -> mailbox.Mailbox:
        root = mailbox.Maildir(self.path, create=False)
        return root if folder == "INBOX" else root.get_folder(folder.replace("/", "."))


def _natural(key: str) -> tuple[int, str]:
    m = re.match(r"(\d+)", key)
    return (int(m.group(1)) if m else 0, key)


def _file_flags(msg: mailbox.Message) -> set[str]:
    flags: set[str] = set()
    if isinstance(msg, mailbox.MaildirMessage):
        f = msg.get_flags()
        names = {"S": "\\seen", "F": "\\flagged", "R": "\\answered", "D": "\\draft"}
        flags |= {names[c] for c in f if c in names}
        if "T" in f:
            flags.add("\\deleted")
    elif isinstance(msg, mailbox.mboxMessage):
        f = msg.get_flags()
        names = {"R": "\\seen", "F": "\\flagged", "A": "\\answered", "D": "\\deleted"}
        flags |= {names[c] for c in f if c in names}
    return flags


def _file_date(msg: mailbox.Message) -> datetime | None:
    if isinstance(msg, mailbox.MaildirMessage) and msg.get_date():
        return datetime.fromtimestamp(msg.get_date(), UTC)
    value = msg.get("Date")
    if value:
        try:
            parsed = email.utils.parsedate_to_datetime(value)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except (TypeError, ValueError):
            return None
    return None
