"""End-to-end views, rules and bulk actions against Stalwart and PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from typing import Any

import pytest
from httpx import AsyncClient

from neutron.jmap.client import JmapClient
from tests.test_stalwart_integration import PASSWORD, _csrf, stalwart_account

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]


async def _deliver(jmap: JmapClient, account: str, sender: str, subject: str, body: str) -> str:
    """Put a brand-new message in the inbox, as if it had just arrived."""
    boxes = await jmap.call("Mailbox/get", {"accountId": account, "ids": None})
    inbox = next(b["id"] for b in boxes["list"] if b.get("role") == "inbox")
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, "me@example.com", subject
    m["Message-ID"] = make_msgid(domain="example.com")
    m["Date"] = format_datetime(datetime.now(UTC))
    m.set_content(body)
    blob = await jmap.upload(account, bytes(m), "message/rfc822")
    result = await jmap.call(
        "Email/import",
        {
            "accountId": account,
            "emails": {
                "n": {
                    "blobId": blob["blobId"],
                    "mailboxIds": {inbox: True},
                    "receivedAt": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                }
            },
        },
    )
    email_id: str = result["created"]["n"]["id"]
    return email_id


async def _state(jmap: JmapClient, account: str, email_id: str) -> dict[str, Any]:
    got = await jmap.call(
        "Email/get",
        {"accountId": account, "ids": [email_id], "properties": ["mailboxIds", "keywords"]},
    )
    boxes = await jmap.call("Mailbox/get", {"accountId": account, "ids": None})
    names = {b["id"]: b["role"] or b["name"] for b in boxes["list"]}
    e = got["list"][0]
    return {
        "boxes": sorted(names[b] for b in e["mailboxIds"]),
        "keywords": sorted(k for k, on in (e.get("keywords") or {}).items() if on),
    }


async def test_views_rules_and_bulk(
    app_client: AsyncClient, stalwart_account: tuple[JmapClient, str, str]
) -> None:
    from neutron.config import Settings
    from neutron.db import engine as db_engine
    from neutron.db.models import Account
    from neutron.rules.engine import run_pending
    from neutron.search.indexer import Indexer
    from neutron.sync.engine import AccountSync

    jmap, jmap_account, address = stalwart_account
    c = app_client
    await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    await c.post("/api/v1/mailbox", json={"address": address}, headers=_csrf(c))
    made = await jmap.call(
        "Mailbox/set", {"accountId": jmap_account, "create": {"s": {"name": "Shop"}}}
    )
    assert "s" in made["created"]
    async with db_engine.session_factory()() as db:
        account = (await db.execute(Account.__table__.select())).first()
        assert account is not None
    sessions = db_engine.session_factory()
    syncer = AccountSync(jmap, sessions, account.id, jmap_account)
    indexer = Indexer(jmap, sessions, Settings(), None)
    await syncer.sync()
    while await indexer.index_text(account.id, jmap_account):
        pass

    async def worker_pass() -> int:
        """What the worker does after new mail: sync, index text, run rules."""
        await syncer.sync()
        while await indexer.index_text(account.id, jmap_account):
            pass
        return await run_pending(jmap, sessions, account.id, jmap_account, "english")

    boxes = (await c.get("/api/v1/mailboxes")).json()
    shop = next(b for b in boxes if b["name"] == "Shop")

    # --- views -------------------------------------------------------------------------
    r = await c.post(
        "/api/v1/views",
        json={"name": "Unread lists", "query": "has:list is:unread"},
        headers=_csrf(c),
    )
    assert r.status_code == 201, r.text
    view = r.json()
    assert view["unread"] == 1  # the weekly digest
    r = await c.patch(f"/api/v1/views/{view['id']}", json={"name": "Lists"}, headers=_csrf(c))
    assert r.json()["name"] == "Lists"
    second = (
        await c.post(
            "/api/v1/views", json={"name": "Files", "query": "has:attachment"}, headers=_csrf(c)
        )
    ).json()
    await c.post(
        "/api/v1/views/reorder", json={"ids": [second["id"], view["id"]]}, headers=_csrf(c)
    )
    assert [v["name"] for v in (await c.get("/api/v1/views")).json()] == ["Files", "Lists"]
    assert (await c.delete(f"/api/v1/views/{second['id']}", headers=_csrf(c))).status_code == 204

    # --- rule validation -----------------------------------------------------------------
    bad = await c.post(
        "/api/v1/rules",
        json={"name": "x", "query": "a", "actions": [{"type": "spam"}, {"type": "trash"}]},
        headers=_csrf(c),
    )
    assert bad.status_code == 422
    inbox_id = next(b["id"] for b in boxes if b["role"] == "inbox")
    bad = await c.post(
        "/api/v1/rules",
        json={
            "name": "x",
            "query": "a",
            "actions": [{"type": "add_label", "mailbox_id": inbox_id}],
        },
        headers=_csrf(c),
    )
    assert bad.status_code == 422  # system folders aren't labels

    # --- rules on new mail ---------------------------------------------------------------
    shop_rule = (
        await c.post(
            "/api/v1/rules",
            json={
                "name": "Shop receipts",
                "query": "from:shop.example OR invoice",
                "actions": [
                    {"type": "archive"},
                    {"type": "read"},
                    {"type": "add_label", "mailbox_id": shop["id"]},
                ],
                "stop": True,
            },
            headers=_csrf(c),
        )
    ).json()
    assert [a["type"] for a in shop_rule["actions"]] == ["add_label", "read", "archive"]
    star_rule = (
        await c.post(
            "/api/v1/rules",
            json={"name": "Star shop", "query": "from:shop.example", "actions": [{"type": "star"}]},
            headers=_csrf(c),
        )
    ).json()

    receipt = await _deliver(
        jmap, jmap_account, "Example Shop <orders@shop.example>", "Order 99", "Thanks!"
    )
    # Matches only on a word in the body, so it proves rules wait for text indexing.
    body_match = await _deliver(
        jmap,
        jmap_account,
        "Billing <billing@utility.example>",
        "November",
        "Your invoice is ready.",
    )
    other = await _deliver(jmap, jmap_account, "Jo <jo@example.org>", "Hi", "Coffee?")
    assert await worker_pass() == 3

    for email_id in (receipt, body_match):
        state = await _state(jmap, jmap_account, email_id)
        assert state["boxes"] == ["Shop", "archive"], state
        assert "$seen" in state["keywords"]
        assert "$flagged" not in state["keywords"]  # the first rule said stop
    assert (await _state(jmap, jmap_account, other))["boxes"] == ["inbox"]
    assert await worker_pass() == 0  # nothing left pending

    rules = {r["name"]: r for r in (await c.get("/api/v1/rules")).json()}
    assert rules["Shop receipts"]["match_count"] == 2
    assert rules["Star shop"]["match_count"] == 0

    page = (
        await c.get("/api/v1/search", params={"q": 'subject:"Order 99"', "sort": "date"})
    ).json()
    log = (await c.get(f"/api/v1/messages/{page['items'][0]['message_id']}/rules")).json()
    assert [entry["rule_name"] for entry in log] == ["Shop receipts"]

    # Mail that was already there when the mailbox was linked is never touched...
    page = (await c.get("/api/v1/search", params={"q": "subject:receipt", "sort": "date"})).json()
    old_receipt = page["items"][0]
    assert inbox_id in old_receipt["mailbox_ids"]
    # ...unless a rule is applied to it explicitly.
    r = await c.post(f"/api/v1/rules/{star_rule['id']}/apply", headers=_csrf(c))
    assert r.json() == {"changed": 2, "capped": False}  # the old receipt and Order 99
    page = (await c.get("/api/v1/search", params={"q": "is:starred", "sort": "date"})).json()
    assert {i["subject"] for i in page["items"]} == {"Your receipt", "Order 99"}

    # --- bulk by query -------------------------------------------------------------------
    unread_before = (await c.get("/api/v1/search/count", params={"q": "in:inbox is:unread"})).json()
    assert unread_before["messages"] >= 2
    r = await c.post(
        "/api/v1/messages/actions", json={"action": "read", "query": "in:inbox"}, headers=_csrf(c)
    )
    assert r.status_code == 200 and r.json()["updated"] >= unread_before["messages"]
    after = (await c.get("/api/v1/search/count", params={"q": "in:inbox is:unread"})).json()
    assert after["messages"] == 0
    assert "$seen" in (await _state(jmap, jmap_account, other))["keywords"]
