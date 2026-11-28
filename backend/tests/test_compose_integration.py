"""End-to-end sending against a real Stalwart server (see test_stalwart_integration)."""

from __future__ import annotations

import asyncio
import secrets
from typing import Any

import pytest
from httpx import AsyncClient

from ailabox.jmap.client import JmapClient
from ailabox.stalwart import ADMIN_USING, admin_account_id
from tests.test_stalwart_integration import (  # the fixture is reused from there
    DOMAIN,
    PASSWORD,
    PDF,
    PNG,
    _csrf,
    stalwart_account,
)

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]


async def _new_account(jmap: JmapClient) -> tuple[str, str]:
    """Create an empty throwaway account; returns (account id, address)."""
    admin = await admin_account_id(jmap)
    found = await jmap.call(
        "x:Domain/query", {"accountId": admin, "filter": {"name": DOMAIN}}, ADMIN_USING
    )
    name = "rx" + secrets.token_hex(4)
    made = await jmap.call(
        "x:Account/set",
        {
            "accountId": admin,
            "create": {
                "u": {
                    "@type": "User",
                    "name": name,
                    "domainId": found["ids"][0],
                    "credentials": {
                        "0": {"@type": "Password", "secret": secrets.token_urlsafe(16)}
                    },
                }
            },
        },
        ADMIN_USING,
    )
    return made["created"]["u"]["id"], f"{name}@{DOMAIN}"


async def _wait_for_mail(jmap: JmapClient, account: str) -> list[dict[str, Any]]:
    for _ in range(40):
        ids = (await jmap.call("Email/query", {"accountId": account}))["ids"]
        if ids:
            got = await jmap.call(
                "Email/get",
                {
                    "accountId": account,
                    "ids": ids,
                    "properties": [
                        "subject",
                        "from",
                        "inReplyTo",
                        "references",
                        "attachments",
                        "textBody",
                        "htmlBody",
                        "bodyValues",
                        "header:Bcc",
                    ],
                    "fetchAllBodyValues": True,
                },
            )
            return list(got["list"])
        await asyncio.sleep(0.25)
    return []


async def test_compose_and_send(
    app_client: AsyncClient, stalwart_account: tuple[JmapClient, str, str]
) -> None:
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account
    from ailabox.sync.engine import AccountSync

    jmap, jmap_account, address = stalwart_account
    c = app_client
    await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    await c.post("/api/v1/mailbox", json={"address": address}, headers=_csrf(c))
    async with db_engine.session_factory()() as db:
        account = (await db.execute(Account.__table__.select())).first()
        assert account is not None
    await AccountSync(jmap, db_engine.session_factory(), account.id, jmap_account).sync()

    rx_id, rx_addr = await _new_account(jmap)
    cc_id, cc_addr = await _new_account(jmap)
    bcc_id, bcc_addr = await _new_account(jmap)
    admin = await admin_account_id(jmap)
    try:
        identities = (await c.get("/api/v1/identities")).json()
        me = next(i for i in identities if i["email"] == address)
        r = await c.patch(
            f"/api/v1/identities/{me['id']}", json={"name": "Test Sender"}, headers=_csrf(c)
        )
        assert r.json()["name"] == "Test Sender"

        suggested = (await c.get("/api/v1/contacts/suggest", params={"q": "ann"})).json()
        assert [s["email"] for s in suggested] == ["ann@example.com"]

        pdf = await c.post(
            "/api/v1/uploads",
            files={"file": ("notes.pdf", PDF, "application/pdf")},
            headers=_csrf(c),
        )
        png = await c.post(
            "/api/v1/uploads", files={"file": ("dot.png", PNG, "image/png")}, headers=_csrf(c)
        )
        assert pdf.status_code == 201 and png.status_code == 201, (pdf.text, png.text)
        attachments = [
            {**{k: pdf.json()[k] for k in ("blob_id", "name", "type")}, "cid": None},
            {**{k: png.json()[k] for k in ("blob_id", "name", "type")}, "cid": "dot@ailabox"},
        ]

        page = (await c.get("/api/v1/conversations")).json()
        lunch = next(i for i in page["items"] if "Lunch" in i["subject"])
        original = (await c.get(f"/api/v1/threads/{lunch['thread_id']}")).json()[0]

        compose: dict[str, Any] = {
            "identity_id": me["id"],
            "to": [{"email": rx_addr, "name": "Receiver"}],
            "cc": [{"email": cc_addr}],
            "bcc": [{"email": bcc_addr}],
            "subject": "Re: Lunch on Friday?",
            "html": '<p>See <b>attached</b>.</p><img src="cid:dot@ailabox"><script>x()</script>',
            "attachments": attachments,
            "reply_to_message_id": original["id"],
        }

        # Drafts save, replace and reload.
        d1 = (await c.post("/api/v1/drafts", json=compose, headers=_csrf(c))).json()["draft_id"]
        r = await c.post("/api/v1/drafts", json={**compose, "draft_id": d1}, headers=_csrf(c))
        d2 = r.json()["draft_id"]
        assert d1 != d2
        assert (await c.get(f"/api/v1/drafts/{d1}")).status_code == 404
        draft = (await c.get(f"/api/v1/drafts/{d2}")).json()
        assert draft["identity_id"] == me["id"]
        assert draft["subject"] == compose["subject"]
        assert 'data-cid="dot@ailabox"' in draft["html"]
        assert "<script" not in draft["html"]
        assert draft["reply_to_message_id"] == original["id"]
        assert [b["email"] for b in draft["bcc"]] == [bcc_addr]

        # A held send can be cancelled and comes back as a draft; nothing is delivered.
        held = await c.post(
            "/api/v1/send",
            json={**compose, "draft_id": d2, "delay_seconds": 120},
            headers=_csrf(c),
        )
        assert held.status_code == 200, held.text
        undo = await c.post(f"/api/v1/send/{held.json()['submission_id']}/cancel", headers=_csrf(c))
        assert undo.status_code == 200, undo.text
        back = (await c.get(f"/api/v1/drafts/{undo.json()['draft_id']}")).json()
        assert back["subject"] == compose["subject"]

        # Send for real.
        r = await c.post(
            "/api/v1/send",
            json={**compose, "draft_id": undo.json()["draft_id"]},
            headers=_csrf(c),
        )
        assert r.status_code == 200, r.text

        for acct in (rx_id, cc_id, bcc_id):
            got = await _wait_for_mail(jmap, acct)
            assert len(got) == 1, f"account {acct} received {len(got)} messages"
            e = got[0]
            assert e["subject"] == "Re: Lunch on Friday?"
            assert e["from"] == [{"name": "Test Sender", "email": address}]
            assert e["header:Bcc"] is None, "Bcc header leaked to recipients"
            assert e["inReplyTo"] and e["references"]
            files = [a["name"] for a in e["attachments"] if a.get("disposition") == "attachment"]
            assert files == ["notes.pdf"]
            assert any((a.get("cid") or "").strip("<>") == "dot@ailabox" for a in e["attachments"])
            text = next(
                e["bodyValues"][p["partId"]]["value"]
                for p in e["textBody"]
                if p["type"] == "text/plain"
            )
            assert "See attached." in text
            html = "".join(e["bodyValues"][p["partId"]]["value"] for p in e["htmlBody"])
            assert "<script" not in html

        # The sent copy is in Sent and in the conversation; no drafts are left over.
        boxes = (await c.get("/api/v1/mailboxes")).json()
        sent_box = next(b for b in boxes if b["role"] == "sent")
        drafts_box = next(b for b in boxes if b["role"] == "drafts")
        thread = (await c.get(f"/api/v1/threads/{lunch['thread_id']}")).json()
        assert len(thread) == 3
        assert sent_box["id"] in thread[-1]["mailbox_ids"]
        assert not thread[-1]["is_draft"]
        left = await c.get("/api/v1/conversations", params={"mailbox_id": drafts_box["id"]})
        assert left.json()["items"] == []
    finally:
        await jmap.call(
            "x:Account/set", {"accountId": admin, "destroy": [rx_id, cc_id, bcc_id]}, ADMIN_USING
        )
