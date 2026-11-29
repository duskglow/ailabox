"""End-to-end label suggestions, AI tags and is:awaiting against Stalwart."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from typing import Any

import pytest
from httpx import AsyncClient

from ailabox.jmap.client import JmapClient
from tests.test_stalwart_integration import PASSWORD, _csrf, stalwart_account

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]

CONCEPTS = [
    {"shop", "order", "receipt", "invoice"},
    {"report", "friday", "deadline"},
    {"lunch", "dinner", "noon"},
]


class ConceptEmbedder:
    model = "fake-concepts"

    async def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        out = []
        for t in texts:
            words = set(re.findall(r"[a-z]+", t.lower()))
            out.append([1.0 if words & c else 0.0 for c in CONCEPTS] + [0.05])
        return out


class FakeLLM:
    model = "fake-llm"
    is_cloud = False

    def __init__(self) -> None:
        self.calls = 0

    async def complete_json(
        self, system: str, prompt: str, schema: dict[str, Any], max_tokens: int = 2000
    ) -> dict[str, Any]:
        self.calls += 1
        asks = "report" in prompt.lower()
        return {
            "label": "none",
            "label_confidence": 0.0,
            "label_reason": "",
            "needs_reply": asks,
            "needs_reply_reason": "Jo asks for the report by Friday." if asks else "",
        }


async def _put(
    jmap: JmapClient, account: str, mailbox: str, sender: str, subject: str, body: str,
    when: datetime | None = None, extra: dict[str, str] | None = None,
) -> str:  # fmt: skip
    when = when or datetime.now(UTC)
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, "someone@example.com", subject
    m["Message-ID"] = make_msgid(domain="example.com")
    m["Date"] = format_datetime(when)
    for k, v in (extra or {}).items():
        m[k] = v
    m.set_content(body)
    blob = await jmap.upload(account, bytes(m), "message/rfc822")
    r = await jmap.call(
        "Email/import",
        {
            "accountId": account,
            "emails": {
                "n": {
                    "blobId": blob["blobId"],
                    "mailboxIds": {mailbox: True},
                    "receivedAt": when.isoformat().replace("+00:00", "Z"),
                }
            },
        },
    )
    email_id: str = r["created"]["n"]["id"]
    return email_id


async def test_suggestions_tags_and_awaiting(
    app_client: AsyncClient, stalwart_account: tuple[JmapClient, str, str]
) -> None:
    from ailabox.ai.classify import classify_pending
    from ailabox.config import Settings
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account
    from ailabox.risk.scorer import score_pending
    from ailabox.rules.engine import run_pending
    from ailabox.search.indexer import Indexer
    from ailabox.sync.engine import AccountSync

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
    shop_jmap = made["created"]["s"]["id"]
    boxes = {
        b["role"]: b["id"]
        for b in (await jmap.call("Mailbox/get", {"accountId": jmap_account, "ids": None}))["list"]
        if b["role"]
    }

    # Three receipts already filed under Shop teach the label.
    for n in range(3):
        await _put(
            jmap, jmap_account, shop_jmap, "Example Shop <orders@shop.example>",
            f"Your order {n}", "Receipt for your order.",
            when=datetime.now(UTC) - timedelta(days=10 + n),
        )  # fmt: skip
    # A message you sent three days ago that nobody answered.
    await _put(
        jmap, jmap_account, boxes["sent"], f"Me <{address}>", "Quote for the deck?",
        "Could you send a quote?", when=datetime.now(UTC) - timedelta(days=3),
    )  # fmt: skip

    async with db_engine.session_factory()() as db:
        account = (await db.execute(Account.__table__.select())).first()
        assert account is not None
    sessions = db_engine.session_factory()
    settings = Settings(ai={"llm_classification": True, "suggest_labels": True})  # type: ignore[arg-type]
    embedder, llm = ConceptEmbedder(), FakeLLM()
    syncer = AccountSync(jmap, sessions, account.id, jmap_account)
    indexer = Indexer(jmap, sessions, settings, embedder)  # type: ignore[arg-type]

    async def worker_pass() -> None:
        await syncer.sync()
        while await indexer.index_text(account.id, jmap_account):
            pass
        await run_pending(jmap, sessions, account.id, jmap_account, "english")
        while await indexer.embed(account.id):
            pass
        while await score_pending(jmap, sessions, settings, account.id, jmap_account):
            pass
        while await classify_pending(
            jmap,
            sessions,
            settings,
            embedder,
            llm,
            account.id,
            jmap_account,  # type: ignore[arg-type]
        ):
            pass

    await worker_pass()
    labels = (await c.get("/api/v1/labels/ai")).json()
    shop = next(lb for lb in labels if lb["label"] == "Shop")
    assert shop["examples"] == 3

    async def newest(q: str) -> dict[str, Any]:
        page = (await c.get("/api/v1/search", params={"q": q, "sort": "date"})).json()
        return dict(page["items"][0])

    # A new receipt gets a Shop suggestion from similar mail.
    await _put(jmap, jmap_account, boxes["inbox"], "Example Shop <orders@shop.example>",
               "Your order 10", "Receipt for your order.")  # fmt: skip
    await worker_pass()
    detail = (
        await c.get(f"/api/v1/messages/{(await newest('subject:"order 10"'))['message_id']}")
    ).json()
    assert [(s["label"], s["source"]) for s in detail["suggestions"]] == [("Shop", "similar")]
    assert detail["suggestions"][0]["confidence"] > 0.9
    assert detail["first_time_sender"] is False
    assert detail["ai_tags"] == []

    pending = (await c.get("/api/v1/suggestions")).json()
    assert len(pending) == 1
    r = await c.post(f"/api/v1/suggestions/{pending[0]['id']}/accept", headers=_csrf(c))
    assert r.status_code == 200 and r.json()["rule_hint"] is None
    got = await jmap.call(
        "Email/query", {"accountId": jmap_account, "filter": {"inMailbox": shop_jmap}}
    )
    assert len(got["ids"]) == 4  # filed in Stalwart itself

    # After three acceptances from one sender, a rule is offered.
    for n in (11, 12):
        await _put(jmap, jmap_account, boxes["inbox"], "Example Shop <orders@shop.example>",
                   f"Your order {n}", "Receipt for your order.")  # fmt: skip
    await worker_pass()
    hints = []
    for s in (await c.get("/api/v1/suggestions")).json():
        hints.append(
            (await c.post(f"/api/v1/suggestions/{s['id']}/accept", headers=_csrf(c))).json()[
                "rule_hint"
            ]
        )
    assert hints[-1] == {
        "query": "from:shop.example", "mailbox_id": shop["mailbox_id"], "label": "Shop", "accepted": 3
    }  # fmt: skip

    # With auto-apply on, the next one is filed without asking.
    r = await c.put(
        f"/api/v1/labels/{shop['mailbox_id']}/ai", json={"suggest": True, "auto_apply_at": 0.9},
        headers=_csrf(c),
    )  # fmt: skip
    assert r.status_code == 204
    await _put(jmap, jmap_account, boxes["inbox"], "Example Shop <orders@shop.example>",
               "Your order 13", "Receipt for your order.")  # fmt: skip
    await worker_pass()
    auto = (await c.get("/api/v1/suggestions", params={"state": "auto"})).json()
    assert [s["subject"] for s in auto] == ["Your order 13"]
    assert (await c.get("/api/v1/suggestions")).json() == []
    msg = await newest('subject:"order 13"')
    assert shop["mailbox_id"] in msg["mailbox_ids"]

    # The language model tags a personal request; a new sender is flagged.
    await _put(jmap, jmap_account, boxes["inbox"], "Jo <jo@example.org>", "Quick favour",
               "Can you send me the report by Friday?")  # fmt: skip
    await worker_pass()
    tagged = await newest("tag:needs-reply")
    assert tagged["subject"] == "Quick favour"
    detail = (await c.get(f"/api/v1/messages/{tagged['message_id']}")).json()
    assert detail["ai_tags"] == ["needs-reply"]
    assert "report" in (detail["ai_note"] or "")
    assert detail["first_time_sender"] is True
    assert detail["suggestions"] == []

    # Conversations waiting on someone else.
    awaiting = (await c.get("/api/v1/search", params={"q": "is:awaiting", "sort": "date"})).json()
    assert [i["subject"] for i in awaiting["items"]] == ["Quote for the deck?"]

    # Reject, and label stats.
    await _put(jmap, jmap_account, boxes["inbox"], "Example Shop <orders@shop.example>",
               "Your order 14", "Receipt for your order.")  # fmt: skip
    await c.put(
        f"/api/v1/labels/{shop['mailbox_id']}/ai",
        json={"suggest": True, "auto_apply_at": None},
        headers=_csrf(c),
    )
    await worker_pass()
    [last] = (await c.get("/api/v1/suggestions")).json()
    await c.post(f"/api/v1/suggestions/{last['id']}/reject", headers=_csrf(c))
    shop = next(lb for lb in (await c.get("/api/v1/labels/ai")).json() if lb["label"] == "Shop")
    assert (shop["accepted"], shop["rejected"], shop["auto"]) == (3, 1, 1)
    assert llm.calls >= 6  # one per new message
