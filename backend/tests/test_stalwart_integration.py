"""End-to-end against a real Stalwart server.

Needs the database variables (see conftest) and:

- AILABOX_TEST_STALWART_URL       e.g. http://127.0.0.1:8080
- AILABOX_TEST_STALWART_USER      an administrator
- AILABOX_TEST_STALWART_PASSWORD

Each run creates a throwaway account in the ``ailabox.test`` domain, imports invented
messages into it, and deletes it afterwards.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from typing import Any

import pytest
from httpx import AsyncClient

from ailabox.jmap.client import JmapClient
from ailabox.stalwart import ADMIN_USING, admin_account_id
from tests.conftest import STALWART

pytestmark = [pytest.mark.db, pytest.mark.stalwart]

DOMAIN = "ailabox.test"
PASSWORD = "a long test password"
PDF = b"%PDF-1.4\n% invented test attachment\n"
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


def _messages(addr: str) -> list[tuple[bytes, datetime]]:
    now = datetime.now(UTC).replace(microsecond=0)
    out: list[tuple[bytes, datetime]] = []

    first_id = make_msgid(domain="example.com")
    m = EmailMessage()
    m["From"] = "Ann Example <ann@example.com>"
    m["To"] = addr
    m["Subject"] = "Lunch on Friday?"
    m["Message-ID"] = first_id
    m["Date"] = format_datetime(now - timedelta(hours=3))
    m.set_content("Are you free for lunch on Friday?\n")
    out.append((bytes(m), now - timedelta(hours=3)))

    m = EmailMessage()
    m["From"] = addr
    m["To"] = "Ann Example <ann@example.com>"
    m["Subject"] = "Re: Lunch on Friday?"
    m["Message-ID"] = make_msgid(domain=DOMAIN)
    m["In-Reply-To"] = first_id
    m["References"] = first_id
    m["Date"] = format_datetime(now - timedelta(hours=2))
    m.set_content("Yes, noon works.\n")
    out.append((bytes(m), now - timedelta(hours=2)))

    m = EmailMessage()
    m["From"] = "Example Shop <orders@shop.example>"
    m["To"] = addr
    m["Subject"] = "Your receipt"
    m["Message-ID"] = make_msgid(domain="shop.example")
    m["Date"] = format_datetime(now - timedelta(hours=1))
    m.set_content("Receipt attached.")
    m.add_alternative(
        '<html><body><p>Thanks!</p><img src="cid:logo@shop.example">'
        '<img src="https://tracker.example/open.gif"><script>alert(1)</script></body></html>',
        subtype="html",
    )
    m.get_payload()[1].add_related(PNG, "image", "png", cid="<logo@shop.example>")
    m.add_attachment(PDF, maintype="application", subtype="pdf", filename="receipt.pdf")
    out.append((bytes(m), now - timedelta(hours=1)))

    m = EmailMessage()
    m["From"] = "Example News <news@list.example>"
    m["To"] = addr
    m["Subject"] = "Weekly digest"
    m["List-Id"] = "Example News <news.list.example>"
    m["List-Unsubscribe"] = "<https://list.example/unsub>"
    m["Message-ID"] = make_msgid(domain="list.example")
    m["Date"] = format_datetime(now)
    m.set_content("This week's news.")
    out.append((bytes(m), now))
    return out


@pytest.fixture
async def stalwart_account() -> AsyncIterator[tuple[JmapClient, str, str]]:
    """A throwaway Stalwart account with four imported messages."""
    jmap = JmapClient(STALWART["url"], STALWART["user"], STALWART["password"])
    admin = await admin_account_id(jmap)
    found = await jmap.call(
        "x:Domain/query", {"accountId": admin, "filter": {"name": DOMAIN}}, ADMIN_USING
    )
    if found["ids"]:
        domain_id = found["ids"][0]
    else:
        made = await jmap.call(
            "x:Domain/set", {"accountId": admin, "create": {"d": {"name": DOMAIN}}}, ADMIN_USING
        )
        domain_id = made["created"]["d"]["id"]
    name = "it" + secrets.token_hex(4)
    made = await jmap.call(
        "x:Account/set",
        {
            "accountId": admin,
            "create": {
                "u": {
                    "@type": "User",
                    "name": name,
                    "domainId": domain_id,
                    "credentials": {
                        "0": {"@type": "Password", "secret": secrets.token_urlsafe(16)}
                    },
                }
            },
        },
        ADMIN_USING,
    )
    account = made["created"]["u"]["id"]
    address = f"{name}@{DOMAIN}"
    try:
        boxes = await jmap.call("Mailbox/get", {"accountId": account, "ids": None})
        inbox = next(b["id"] for b in boxes["list"] if b.get("role") == "inbox")
        imports: dict[str, Any] = {}
        for i, (raw, received) in enumerate(_messages(address)):
            blob = await jmap.upload(account, raw, "message/rfc822")
            imports[f"m{i}"] = {
                "blobId": blob["blobId"],
                "mailboxIds": {inbox: True},
                "keywords": {},
                "receivedAt": received.isoformat().replace("+00:00", "Z"),
            }
        result = await jmap.call("Email/import", {"accountId": account, "emails": imports})
        assert len(result.get("created") or {}) == 4, result
        yield jmap, account, address
    finally:
        await jmap.call("x:Account/set", {"accountId": admin, "destroy": [account]}, ADMIN_USING)
        await jmap.aclose()


def _csrf(c: AsyncClient) -> dict[str, str]:
    return {"X-CSRF-Token": c.cookies.get("ailabox_csrf", "")}


async def test_sync_read_and_act(
    app_client: AsyncClient, stalwart_account: tuple[JmapClient, str, str]
) -> None:
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account
    from ailabox.sync.engine import AccountSync

    jmap, jmap_account, address = stalwart_account
    c = app_client
    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201

    assert (await c.get("/api/v1/mailboxes")).status_code == 409  # not linked yet
    r = await c.post("/api/v1/mailbox", json={"address": address}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    assert r.json()["email_address"] == address

    # Sync once, as the worker would.
    async with db_engine.session_factory()() as db:
        account = (await db.execute(Account.__table__.select())).first()
        assert account is not None
    syncer = AccountSync(jmap, db_engine.session_factory(), account.id, jmap_account)
    assert await syncer.sync() is True
    assert await syncer.sync() is False  # nothing new

    boxes = (await c.get("/api/v1/mailboxes")).json()
    inbox = next(b for b in boxes if b["role"] == "inbox")
    assert inbox["total"] == 3  # four messages, three conversations

    page = (await c.get("/api/v1/conversations", params={"mailbox_id": inbox["id"]})).json()
    subjects = [i["subject"] for i in page["items"]]
    assert subjects == ["Weekly digest", "Your receipt", "Re: Lunch on Friday?"]
    lunch = page["items"][2]
    assert lunch["count"] == 2 and lunch["unread"] is True
    assert lunch["senders"] == ["Ann Example", address]

    thread = (await c.get(f"/api/v1/threads/{lunch['thread_id']}")).json()
    assert [m["subject"] for m in thread] == ["Lunch on Friday?", "Re: Lunch on Friday?"]

    # Conversations off: one row per message, each opening just itself.
    r = await c.patch("/api/v1/preferences", json={"conversations": False}, headers=_csrf(c))
    assert r.status_code == 200 and r.json()["conversations"] is False
    rows = (await c.get("/api/v1/conversations", params={"mailbox_id": inbox["id"]})).json()
    assert len(rows["items"]) == 4 and all(i["count"] == 1 for i in rows["items"])
    reply = next(i for i in rows["items"] if i["subject"] == "Re: Lunch on Friday?")
    assert reply["thread_id"].startswith("m:")
    one = (await c.get(f"/api/v1/threads/{reply['thread_id']}")).json()
    assert [m["subject"] for m in one] == ["Re: Lunch on Friday?"]
    assert one[0]["thread_id"] == lunch["thread_id"]  # to show the whole conversation
    r = await c.post(
        "/api/v1/messages/actions",
        json={"action": "read", "thread_ids": [reply["thread_id"]]},
        headers=_csrf(c),
    )
    assert r.json()["updated"] == 1  # that message only, not the conversation
    two = (await c.get("/api/v1/conversations", params={"limit": 2})).json()
    assert len(two["items"]) == 2 and two["next_cursor"]
    rest = (
        await c.get("/api/v1/conversations", params={"limit": 2, "cursor": two["next_cursor"]})
    ).json()
    assert not {i["thread_id"] for i in two["items"]} & {i["thread_id"] for i in rest["items"]}
    r = await c.patch("/api/v1/preferences", json={"conversations": True}, headers=_csrf(c))
    assert r.json()["conversations"] is True
    paged = (await c.get("/api/v1/conversations", params={"limit": 2})).json()
    assert paged["next_cursor"]
    after = (
        await c.get("/api/v1/conversations", params={"limit": 2, "cursor": paged["next_cursor"]})
    ).json()
    assert [i["subject"] for i in paged["items"] + after["items"]] == subjects

    receipt = page["items"][1]
    detail = (await c.get(f"/api/v1/messages/{receipt['message_id']}")).json()
    assert "<script" not in detail["html"] and "tracker.example" not in detail["html"]
    assert detail["remote_images"] == 1
    assert "/blobs/" in detail["html"]  # the inline logo
    assert [a["name"] for a in detail["attachments"]] == ["receipt.pdf"]
    blob = await c.get(detail["attachments"][0]["download_url"])
    assert blob.status_code == 200 and blob.content == PDF
    assert "attachment" in blob.headers["content-disposition"]
    assert "sandbox" in blob.headers["content-security-policy"]

    with_images = (
        await c.get(f"/api/v1/messages/{receipt['message_id']}", params={"images": True})
    ).json()
    assert "/api/v1/proxy/image?u=https%3A%2F%2Ftracker.example" in with_images["html"]

    digest = page["items"][0]
    detail = (await c.get(f"/api/v1/messages/{digest['message_id']}")).json()
    assert detail["list_unsubscribe"] == "<https://list.example/unsub>"

    # Archive the lunch conversation and mark the digest read, through JMAP.
    r = await c.post(
        "/api/v1/messages/actions",
        json={"action": "archive", "thread_ids": [lunch["thread_id"]]},
        headers=_csrf(c),
    )
    assert r.json()["updated"] == 2
    r = await c.post(
        "/api/v1/messages/actions",
        json={"action": "read", "message_ids": [digest["message_id"]]},
        headers=_csrf(c),
    )
    assert r.json()["updated"] == 1

    page = (await c.get("/api/v1/conversations", params={"mailbox_id": inbox["id"]})).json()
    assert [i["subject"] for i in page["items"]] == ["Weekly digest", "Your receipt"]
    assert page["items"][0]["unread"] is False

    # Stalwart itself has the change, so IMAP clients see it too.
    emails = await jmap.call(
        "Email/get",
        {"accountId": jmap_account, "ids": None, "properties": ["subject", "mailboxIds"]},
    )
    boxes = (await c.get("/api/v1/mailboxes")).json()
    archive_jmap = await jmap.call("Mailbox/get", {"accountId": jmap_account, "ids": None})
    archive_id = next(b["id"] for b in archive_jmap["list"] if b.get("role") == "archive")
    lunch_emails = [e for e in emails["list"] if "Lunch" in e["subject"]]
    assert all(e["mailboxIds"] == {archive_id: True} for e in lunch_emails)
    assert any(b["role"] == "archive" for b in boxes)

    # Mail from your own systems comes out of Junk (ailabox/risk/scorer.py).
    from ailabox.db.models import Message
    from ailabox.mail.service import apply_action

    r = await c.post(
        "/api/v1/messages/actions",
        json={"action": "spam", "message_ids": [receipt["message_id"]]},
        headers=_csrf(c),
    )
    assert r.json()["updated"] == 1
    sessions = db_engine.session_factory()
    async with sessions() as db:
        msg = await db.get(Message, uuid.UUID(receipt["message_id"]))
        assert msg is not None and "$junk" in msg.keywords
        moved = await apply_action(
            db, sessions, jmap, account.id, jmap_account, [msg], "out_of_junk"
        )
        assert moved == 1
        jmap_id = msg.jmap_id
    got = await jmap.call(
        "Email/get",
        {"accountId": jmap_account, "ids": [jmap_id], "properties": ["mailboxIds", "keywords"]},
    )
    inbox_jmap = next(b["id"] for b in archive_jmap["list"] if b.get("role") == "inbox")
    assert got["list"][0]["mailboxIds"] == {inbox_jmap: True}
    assert "$junk" not in got["list"][0]["keywords"]
    assert got["list"][0]["keywords"].get("$notjunk") is True
