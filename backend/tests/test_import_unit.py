"""Unit tests: folder mapping, IMAP name encoding and LIST parsing, secrets, file sources."""

from __future__ import annotations

import mailbox
import socket
from email.message import EmailMessage
from pathlib import Path

import pytest

from ailabox.importer.folders import (
    decode_mutf7,
    encode_mutf7,
    parse_list_line,
    plan_folder,
    plan_folders,
)
from ailabox.importer.sources import (
    ImapSettings,
    ImapSource,
    MaildirSource,
    MboxSource,
    SourceError,
    message_key,
)


def test_mutf7_round_trip() -> None:
    assert decode_mutf7("Entw&APw-rfe") == "Entwürfe"
    assert decode_mutf7("&ZeVnLIqe-") == "日本語"
    assert decode_mutf7("Tom &- Jerry") == "Tom & Jerry"
    for name in ["Entwürfe", "日本語", "Tom & Jerry", "Plain", "Ünïcödé/Sub"]:
        assert decode_mutf7(encode_mutf7(name)) == name
    assert encode_mutf7("Entwürfe") == "Entw&APw-rfe"


def test_parse_list_line() -> None:
    assert parse_list_line('(\\HasNoChildren \\Sent) "/" "Sent"') == (
        {"\\hasnochildren", "\\sent"},
        "/",
        "Sent",
    )
    assert parse_list_line('(\\Noselect) "." Folders') == ({"\\noselect"}, ".", "Folders")
    assert parse_list_line('() NIL "with \\"quote\\""') == (set(), "", 'with "quote"')
    assert parse_list_line("garbage") is None


def test_proton_bridge_layout() -> None:
    folders = [
        ("INBOX", set(), "/"),
        ("Sent", set(), "/"),
        ("Drafts", set(), "/"),
        ("Spam", set(), "/"),
        ("Trash", set(), "/"),
        ("Archive", set(), "/"),
        ("All Mail", set(), "/"),
        ("Starred", set(), "/"),
        ("Folders", {"\\noselect"}, "/"),
        ("Folders/Work", set(), "/"),
        ("Folders/Work/Projects", set(), "/"),
        ("Labels", {"\\noselect"}, "/"),
        ("Labels/Important", set(), "/"),
    ]
    plans = plan_folders(folders)
    by = {p.name: (p.kind, p.target) for p in plans}
    assert by["INBOX"] == ("role", "inbox")
    assert by["Spam"] == ("role", "junk")
    assert by["Archive"] == ("role", "archive")
    assert by["Folders/Work"] == ("label", "Work")
    assert by["Folders/Work/Projects"] == ("label", "Work/Projects")
    assert by["Labels/Important"] == ("label", "Important")
    assert by["All Mail"] == ("all", "archive")
    assert by["Starred"][0] == "skip" and by["Folders"][0] == "skip"
    order = [p.name for p in plans]
    assert order[0] == "INBOX"
    assert order.index("Labels/Important") > order.index("Trash") > order.index("Folders/Work")
    assert order.index("All Mail") > order.index("Labels/Important")


def test_gmail_and_special_use() -> None:
    assert plan_folder("[Gmail]/All Mail", {"\\all"}, "/").kind == "all"
    assert plan_folder("[Gmail]/Sent Mail", {"\\sent"}, "/").target == "sent"
    assert plan_folder("[Gmail]/Starred", {"\\flagged"}, "/").kind == "skip"
    assert plan_folder("[Gmail]/Important", set(), "/").target == "[Gmail]/Important"
    assert plan_folder("Gesendet", {"\\sent"}, "/").target == "sent"
    assert plan_folder("Deleted Items", set(), "/").target == "trash"
    assert plan_folder("Clients.Acme", set(), ".").target == "Clients/Acme"


def test_bridge_escaped_slashes() -> None:
    # Proton labels with "/" in their names, as Bridge lists them.
    plan = plan_folder("Labels/Business\\/Financial\\/Amazon", set(), "/")
    assert (plan.kind, plan.target) == ("label", "Business/Financial/Amazon")
    assert plan_folder("Folders/News\\/Politics", set(), "/").target == "News/Politics"
    # Bridge's made-up parents for them hold no mail.
    assert plan_folder("Labels/Business\\", {"\\noselect"}, "/").kind == "skip"


def test_message_key() -> None:
    assert message_key(" <ABC@Example.com> ") == message_key("abc@example.com")
    assert message_key(None, b"one") != message_key(None, b"two")


def test_secrets_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    from ailabox import keys

    monkeypatch.setattr(keys, "_cache", b"k" * 40)
    token = keys.encrypt("bridge password", "import-source")
    assert "bridge" not in token
    assert keys.decrypt(token, "import-source") == "bridge password"
    with pytest.raises(ValueError):
        keys.decrypt(token, "other-use")
    monkeypatch.setattr(keys, "_cache", b"z" * 40)
    with pytest.raises(ValueError):
        keys.decrypt(token, "import-source")


def _msg(subject: str, msgid: str | None) -> EmailMessage:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "a@example.com", "b@example.com", subject
    if msgid:
        m["Message-ID"] = msgid
    m["Date"] = "Tue, 03 Feb 2026 10:00:00 +0000"
    m.set_content("hi")
    return m


def test_mbox_source(tmp_path: Path) -> None:
    path = tmp_path / "Sent.mbox"
    box = mailbox.mbox(path)
    one = mailbox.mboxMessage(_msg("one", "<1@example.com>"))
    one.set_flags("RF")
    box.add(one)
    box.add(_msg("two", None))
    box.close()
    src = MboxSource(path)
    [folder] = src.folders()
    assert (folder.name, folder.count) == ("Sent", 2)
    assert plan_folder(folder.name, folder.flags).target == "sent"
    assert src.open("Sent") == (1, 2)
    assert src.uids_after(0) == [1, 2] and src.uids_after(1) == [2]
    h1, h2 = src.headers([1, 2])
    assert h1.message_id == "1@example.com" and {"\\seen", "\\flagged"} <= h1.flags
    assert h2.message_id is None and h1.received and h1.received.year == 2026
    assert b"Subject: two" in src.raw([2])[2]
    src.close()
    with pytest.raises(SourceError):
        MboxSource(tmp_path / "missing.mbox")


def test_maildir_source(tmp_path: Path) -> None:
    root = mailbox.Maildir(tmp_path / "md")
    msg = mailbox.MaildirMessage(_msg("in inbox", "<i@example.com>"))
    msg.set_flags("S")
    root.add(msg)
    work = root.add_folder("Work")
    work.add(_msg("in work", "<w@example.com>"))
    src = MaildirSource(tmp_path / "md")
    names = {f.name: f.count for f in src.folders()}
    assert names == {"INBOX": 1, "Work": 1}
    src.open("Work")
    [h] = src.headers([1])
    assert h.message_id == "w@example.com"
    src.open("INBOX")
    [h] = src.headers([1])
    assert "\\seen" in h.flags
    src.close()
    with pytest.raises(SourceError):
        MaildirSource(tmp_path)


def test_loopback_address_explains_the_container() -> None:
    with socket.socket() as s:  # a port that was free a moment ago
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    source = ImapSource(ImapSettings("127.0.0.1", port, "starttls", False, "u", "p"))
    with pytest.raises(SourceError, match="its own container"):
        source.connect()


def test_bridge_search_with_nothing_to_find() -> None:
    """Proton Mail Bridge answers NO "no such message" instead of an empty search."""

    class Conn:
        def uid(self, *args: object) -> tuple[str, list[bytes]]:
            return "NO", [b"no such message"]

    source = ImapSource(ImapSettings("bridge.example", 1143, "starttls", False, "u", "p"))
    source.conn = Conn()  # type: ignore[assignment]
    assert source.uids_after(0) == []

    class Broken:
        def uid(self, *args: object) -> tuple[str, list[bytes]]:
            return "NO", [b"server unavailable"]

    source.conn = Broken()  # type: ignore[assignment]
    with pytest.raises(SourceError, match="Searching failed"):
        source.uids_after(0)
