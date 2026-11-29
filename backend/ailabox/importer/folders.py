"""Where each source folder's mail goes.

Folders with a special use (Sent, Drafts, Junk, Trash, Archive), whether marked by the
server or recognised by name, map to the matching Ailabox folder. Everything else
becomes a label of the same name.

Proton Mail Bridge shows custom folders under ``Folders/`` and labels under
``Labels/``; both become labels without that prefix. A message with several labels
appears in several folders, so folders are imported in an order where each message is
first stored once, in its real folder, and later folders only add labels to it.

"All Mail" (the IMAP ``\\All`` folder) contains every message again. It is read last,
and only messages not already imported are stored, in Archive: that's where Gmail keeps
archived mail. "Starred" (``\\Flagged``) is skipped; stars come from the message flags.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from typing import Literal

Kind = Literal["role", "label", "all", "skip"]

ROLE_FLAGS = {
    "\\sent": "sent",
    "\\drafts": "drafts",
    "\\junk": "junk",
    "\\trash": "trash",
    "\\archive": "archive",
}
ROLE_NAMES = {
    "sent": "sent", "sent items": "sent", "sent messages": "sent", "sent mail": "sent",
    "drafts": "drafts", "draft": "drafts",
    "spam": "junk", "junk": "junk", "junk mail": "junk", "junk e-mail": "junk",
    "bulk mail": "junk",
    "trash": "trash", "deleted items": "trash", "deleted messages": "trash", "bin": "trash",
    "archive": "archive", "archives": "archive",
}  # fmt: skip
VIRTUAL_NAMES = {"starred": "\\flagged", "all mail": "\\all", "flagged": "\\flagged"}
PROTON_PREFIXES = ("Folders/", "Labels/")
# Order of import: real folders first, Proton labels after, All Mail last.
ORDER = {"inbox": 0, "archive": 1, "sent": 2, "drafts": 3, "label": 4, "junk": 5, "trash": 6}


@dataclass
class FolderPlan:
    name: str  # as the source shows it (decoded)
    kind: Kind
    target: str  # role name for "role"/"all", label path for "label", "" for "skip"
    note: str
    order: int


def decode_mutf7(name: str) -> str:
    """Decode an IMAP mailbox name (modified UTF-7, RFC 3501 section 5.1.3)."""

    def chunk(m: re.Match[str]) -> str:
        body = m.group(1)
        if body == "":
            return "&"
        b64 = body.replace(",", "/")
        b64 += "=" * (-len(b64) % 4)
        try:
            return base64.b64decode(b64).decode("utf-16-be")
        except (ValueError, UnicodeDecodeError):
            return m.group(0)

    return re.sub(r"&([A-Za-z0-9+,]*)-", chunk, name)


def encode_mutf7(name: str) -> str:
    """Encode a mailbox name for IMAP commands."""
    out: list[str] = []
    pending: list[str] = []

    def flush() -> None:
        if pending:
            raw = "".join(pending).encode("utf-16-be")
            out.append("&" + base64.b64encode(raw).decode().rstrip("=").replace("/", ",") + "-")
            pending.clear()

    for ch in name:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            pending.append(ch)
    flush()
    return "".join(out)


LIST_RE = re.compile(r'^\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>.+)$')


def parse_list_line(line: str) -> tuple[set[str], str, str] | None:
    """One IMAP LIST response line → (lower-case flags, delimiter, raw encoded name)."""
    m = LIST_RE.match(line.strip())
    if not m:
        return None
    flags = {f.lower() for f in m.group("flags").split()}
    delim = m.group("delim")
    delim = "" if delim == "NIL" else delim[1:-1].replace("\\\\", "\\").replace('\\"', '"')
    name = m.group("name").strip()
    if name.startswith('"') and name.endswith('"'):
        name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return flags, delim, name


def plan_folder(name: str, flags: set[str], delimiter: str = "/") -> FolderPlan:
    """Decide what happens to one folder's mail. ``name`` is decoded."""
    path = name.replace(delimiter, "/") if delimiter and delimiter != "/" else name
    if not delimiter or delimiter == "/":
        # Proton Mail Bridge writes a "/" inside a label's name as "\/" (a label called
        # "Business/Amazon" is "Labels/Business\/Amazon"). Labels nest on "/", so read it
        # as nesting, the way the name reads, instead of keeping the backslashes.
        path = path.replace("\\/", "/")
    lower = path.lower()
    flags = {f.lower() for f in flags} | (
        {VIRTUAL_NAMES[lower]} if lower in VIRTUAL_NAMES else set()
    )
    if "\\noselect" in flags or "\\nonexistent" in flags:
        return FolderPlan(name, "skip", "", "Holds no mail itself", 99)
    if lower == "inbox":
        return FolderPlan(name, "role", "inbox", "Inbox", ORDER["inbox"])
    if "\\all" in flags:
        return FolderPlan(
            name, "all", "archive", "Only mail not in another folder, into Archive", 100
        )
    if "\\flagged" in flags:
        return FolderPlan(name, "skip", "", "Stars are kept from each message's flags", 99)
    role = next((ROLE_FLAGS[f] for f in flags if f in ROLE_FLAGS), None) or ROLE_NAMES.get(lower)
    if role:
        return FolderPlan(name, "role", role, role.capitalize(), ORDER[role])
    label = path
    order = ORDER["label"]
    for prefix in PROTON_PREFIXES:
        if path.startswith(prefix):
            label = path[len(prefix) :]
            if prefix == "Labels/":
                order = ORDER["trash"] + 1  # after every real folder
            break
    if not label.strip("/"):
        return FolderPlan(name, "skip", "", "Holds no mail itself", 99)
    return FolderPlan(name, "label", label.strip("/"), f"Label {label.strip('/')}", order)


def plan_folders(folders: list[tuple[str, set[str], str]]) -> list[FolderPlan]:
    """Plans for (decoded name, flags, delimiter) folders, in import order."""
    plans = [plan_folder(n, f, d) for n, f, d in folders]
    return sorted(plans, key=lambda p: (p.order, p.name.lower()))
