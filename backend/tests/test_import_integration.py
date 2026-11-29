"""End-to-end import over IMAP (from a second Stalwart account) and from an mbox file.

The source account mimics Proton Mail Bridge: custom folders under Folders/, labels
under Labels/, and labelled messages appearing in several folders.
"""

from __future__ import annotations

import mailbox
import os
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
from httpx import AsyncClient

from ailabox.jmap.client import JmapClient
from ailabox.stalwart import ADMIN_USING, admin_account_id
from tests.conftest import STALWART
from tests.test_stalwart_integration import DOMAIN, PASSWORD, _csrf, stalwart_account

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]

IMAP_HOST = os.environ.get("AILABOX_TEST_IMAP_HOST") or urlparse(STALWART["url"]).hostname or ""
IMAP_PORT = int(os.environ.get("AILABOX_TEST_IMAP_PORT", "993"))


def _raw(subject: str, msgid: str | None, when: datetime, to: str = "me@example.com") -> bytes:
    m = EmailMessage()
    m["From"] = "Sender Example <sender@example.com>"
    m["To"] = to
    m["Subject"] = subject
    if msgid:
        m["Message-ID"] = msgid
    m["Date"] = format_datetime(when)
    m.set_content(f"Body of {subject}.\n")
    return bytes(m)


class Source:
    def __init__(self, jmap: JmapClient, account: str, address: str, password: str):
        self.jmap, self.account, self.address, self.password = jmap, account, address, password
        self.boxes: dict[str, str] = {}

    async def mailbox(self, path: str, role: str | None = None) -> str:
        if path in self.boxes:
            return self.boxes[path]
        parent = None
        if "/" in path:
            parent = await self.mailbox(path.rsplit("/", 1)[0])
        spec: dict[str, Any] = {"name": path.rsplit("/", 1)[-1], "parentId": parent}
        if role:
            spec["role"] = role
        made = await self.jmap.call(
            "Mailbox/set", {"accountId": self.account, "create": {"m": spec}}
        )
        self.boxes[path] = made["created"]["m"]["id"]
        return self.boxes[path]

    async def put(self, raw: bytes, folders: list[str], when: datetime, kw: list[str]) -> None:
        blob = await self.jmap.upload(self.account, raw, "message/rfc822")
        await self.jmap.call(
            "Email/import",
            {
                "accountId": self.account,
                "emails": {
                    "e": {
                        "blobId": blob["blobId"],
                        "mailboxIds": {self.boxes[f]: True for f in folders},
                        "keywords": {k: True for k in kw},
                        "receivedAt": when.isoformat().replace("+00:00", "Z"),
                    }
                },
            },
        )


@pytest.fixture
async def imap_source() -> AsyncIterator[Source]:
    """A second throwaway Stalwart account with a known password, laid out like Bridge."""
    jmap = JmapClient(STALWART["url"], STALWART["user"], STALWART["password"])
    admin = await admin_account_id(jmap)
    found = await jmap.call(
        "x:Domain/query", {"accountId": admin, "filter": {"name": DOMAIN}}, ADMIN_USING
    )
    name, password = "src" + secrets.token_hex(4), secrets.token_urlsafe(16)
    made = await jmap.call(
        "x:Account/set",
        {
            "accountId": admin,
            "create": {
                "u": {
                    "@type": "User",
                    "name": name,
                    "domainId": found["ids"][0],
                    "credentials": {"0": {"@type": "Password", "secret": password}},
                }
            },
        },
        ADMIN_USING,
    )
    account = made["created"]["u"]["id"]
    try:
        src = Source(jmap, account, f"{name}@{DOMAIN}", password)
        boxes = await jmap.call("Mailbox/get", {"accountId": account, "ids": None})
        for b in boxes["list"]:
            if b.get("role"):
                src.boxes[b["role"]] = b["id"]
        if "archive" not in src.boxes:
            src.boxes["archive"] = await src.mailbox("Archive", "archive")
        await src.mailbox("Folders/Work")
        await src.mailbox("Labels/Important")
        yield src
    finally:
        await jmap.call("x:Account/set", {"accountId": admin, "destroy": [account]}, ADMIN_USING)


async def _target_emails(jmap: JmapClient, account: str) -> list[dict[str, Any]]:
    ids = (await jmap.call("Email/query", {"accountId": account, "limit": 500}))["ids"]
    got = await jmap.call(
        "Email/get",
        {
            "accountId": account,
            "ids": ids,
            "properties": ["subject", "mailboxIds", "keywords", "messageId", "receivedAt"],
        },
    )
    return list(got["list"])


async def _boxes(jmap: JmapClient, account: str) -> dict[str, str]:
    """Mailbox id → role, or name for labels (with parent names)."""
    got = (await jmap.call("Mailbox/get", {"accountId": account, "ids": None}))["list"]
    by_id = {b["id"]: b for b in got}

    def path(b: dict[str, Any]) -> str:
        parent = by_id.get(b.get("parentId") or "")
        return f"{path(parent)}/{b['name']}" if parent else b["name"]

    return {b["id"]: b.get("role") or path(b) for b in got}


async def test_import_from_imap_and_mbox(
    app_client: AsyncClient,
    stalwart_account: tuple[JmapClient, str, str],
    imap_source: Source,
    tmp_path: Path,
) -> None:
    from ailabox.config import Settings
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, ImportJob
    from ailabox.importer.engine import claim_job, run_job
    from ailabox.sync.engine import AccountSync

    jmap, target, address = stalwart_account
    src = imap_source
    c = app_client
    await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    await c.post("/api/v1/mailbox", json={"address": address}, headers=_csrf(c))
    sessions = db_engine.session_factory()
    async with sessions() as db:
        account = (await db.execute(Account.__table__.select())).first()
        assert account is not None
    syncer = AccountSync(jmap, sessions, account.id, target)
    await syncer.sync()
    settings = Settings(stalwart={"url": STALWART["url"]})  # type: ignore[arg-type]

    # The source mailbox.
    old = datetime.now(UTC).replace(microsecond=0) - timedelta(days=30)
    already = next(e for e in await _target_emails(jmap, target) if e["subject"] == "Your receipt")
    await src.put(
        _raw("Both inbox and labelled", make_msgid(domain="example.com"), old),
        ["inbox", "Labels/Important"],
        old,
        ["$seen", "$flagged"],
    )
    await src.put(
        _raw("Work and labelled", make_msgid(domain="example.com"), old),
        ["Folders/Work", "Labels/Important"],
        old,
        ["$seen"],
    )
    await src.put(
        _raw("I sent this", make_msgid(domain="example.com"), old), ["sent"], old, ["$seen"]
    )
    await src.put(_raw("Archived", make_msgid(domain="example.com"), old), ["archive"], old, [])
    await src.put(_raw("Thrown away", make_msgid(domain="example.com"), old), ["trash"], old, [])
    await src.put(_raw("No message id", None, old), ["inbox"], old, [])
    # A copy of mail the target already has: it gets the label, not a second copy.
    await src.put(
        _raw("Your receipt", f"<{already['messageId'][0]}>", old),
        ["Labels/Important"],
        old,
        [],
    )
    imap = {
        "host": IMAP_HOST,
        "port": IMAP_PORT,
        "security": "tls",
        "verify_tls": False,
        "username": src.address,
        "password": src.password,
    }

    # Wrong password, then the preview.
    bad = await c.post(
        "/api/v1/imports/check", json={**imap, "password": "wrong"}, headers=_csrf(c)
    )
    assert bad.status_code == 422, bad.text
    r = await c.post("/api/v1/imports/check", json=imap, headers=_csrf(c))
    assert r.status_code == 200, r.text
    plan = {f["name"]: (f["kind"], f["target"]) for f in r.json()["folders"]}
    assert plan["INBOX"] == ("role", "inbox")
    assert plan["Folders/Work"] == ("label", "Work")
    assert plan["Labels/Important"] == ("label", "Important")
    names = [f["name"] for f in r.json()["folders"]]
    assert names.index("Labels/Important") > names.index("Folders/Work")

    # How big it is, from the sizes the source reports.
    r = await c.post("/api/v1/imports/size", json=imap, headers=_csrf(c))
    assert r.status_code == 200, r.text
    size = r.json()
    # 7 messages, 2 of them in two folders: counted once with an All Mail folder, else twice.
    assert size["messages"] == (7 if size["exact"] else 9), size
    assert size["bytes"] > size["messages"] * 100
    assert 0 < size["index_low"] <= size["index_high"]
    assert size["index_now"] and size["index_now"] > 0

    # Start it, and run it as the worker would.
    r = await c.post("/api/v1/imports", json={**imap, "name": "Old provider"}, headers=_csrf(c))
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["status"] == "queued" and job["password_stored"] is True
    job_id = await claim_job(sessions)
    assert str(job_id) == job["id"]
    assert await run_job(jmap, sessions, settings, job_id) == "done"

    detail = (await c.get(f"/api/v1/imports/{job['id']}")).json()
    assert detail["status"] == "done", detail
    t = detail["totals"]
    assert (t["imported"], t["linked"], t["failed"]) == (6, 3, 0), detail

    boxes = await _boxes(jmap, target)
    emails = {e["subject"]: e for e in await _target_emails(jmap, target)}
    where = {s: {boxes[b] for b in e["mailboxIds"]} for s, e in emails.items()}
    assert where["Both inbox and labelled"] == {"inbox", "Important"}
    assert emails["Both inbox and labelled"]["keywords"].get("$flagged")
    assert where["Work and labelled"] == {"Work", "Important"}
    assert where["I sent this"] == {"sent"}
    assert where["Archived"] == {"archive"}
    assert where["Thrown away"] == {"trash"}
    assert where["No message id"] == {"inbox"}
    assert where["Your receipt"] == {"inbox", "Important"}
    assert emails["Archived"]["receivedAt"].startswith(old.date().isoformat())
    subjects = [e["subject"] for e in await _target_emails(jmap, target)]
    assert len(subjects) == len(set(subjects)), "nothing stored twice"

    # Run it again after new mail arrives at the source: only the new message comes in.
    await src.put(_raw("Arrived later", make_msgid(domain="example.com"), old), ["inbox"], old, [])
    r = await c.post(f"/api/v1/imports/{job['id']}/run", json={}, headers=_csrf(c))
    assert r.status_code == 200 and r.json()["status"] == "queued"
    assert await run_job(jmap, sessions, settings, await claim_job(sessions)) == "done"
    detail = (await c.get(f"/api/v1/imports/{job['id']}")).json()
    assert detail["totals"]["imported"] == 7
    subjects = [e["subject"] for e in await _target_emails(jmap, target)]
    assert subjects.count("Arrived later") == 1 and len(subjects) == len(set(subjects))

    # Cancelling: a queued import is cancelled at once.
    await c.post(f"/api/v1/imports/{job['id']}/run", json={}, headers=_csrf(c))
    r = await c.post(f"/api/v1/imports/{job['id']}/cancel", headers=_csrf(c))
    assert r.json()["status"] == "cancelled"
    assert await claim_job(sessions) is None

    # An mbox file: one message already imported, one new, into a label named for the file.
    box = mailbox.mbox(tmp_path / "Old mail.mbox")
    box.add(_raw("Archived", emails["Archived"]["messageId"][0].join("<>"), old))
    box.add(_raw("From a file", make_msgid(domain="example.com"), old))
    box.close()
    await syncer.sync()
    async with sessions() as db:
        file_job = ImportJob(
            account_id=account.id,
            name="mbox",
            kind="mbox",
            source={"path": str(tmp_path / "Old mail.mbox")},
            status="running",
            cancel_requested=False,
            problems=[],
        )
        db.add(file_job)
        await db.commit()
        file_id = file_job.id
    assert await run_job(jmap, sessions, settings, file_id) == "done"
    boxes = await _boxes(jmap, target)
    emails = {e["subject"]: e for e in await _target_emails(jmap, target)}
    assert {boxes[b] for b in emails["From a file"]["mailboxIds"]} == {"Old mail"}
    assert {boxes[b] for b in emails["Archived"]["mailboxIds"]} == {"archive", "Old mail"}

    # Forget the IMAP import; its mail stays.
    assert (await c.delete(f"/api/v1/imports/{job['id']}", headers=_csrf(c))).status_code == 204
    assert all(j["id"] != job["id"] for j in (await c.get("/api/v1/imports")).json())
    assert "Arrived later" in {e["subject"] for e in await _target_emails(jmap, target)}
