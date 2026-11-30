"""Sorting existing mail: a pass over invented messages with hand-made embeddings, then
reviewing its suggestions in groups. Database only; label changes are faked."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tests.test_stalwart_integration import PASSWORD, _csrf

pytestmark = [pytest.mark.db]

MODEL = "test-embed"
RECEIPT = [1.0, 0.05, 0.0]
TRAVEL = [0.0, 0.1, 1.0]


class FakeEmbedder:
    model = MODEL


async def _setup(c: AsyncClient) -> uuid.UUID:
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account

    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    async with db_engine.session_factory()() as db:
        account = await db.scalar(select(Account))
        assert account is not None
        account.jmap_account_id = "acct"
        account.email_address = "me@example.com"
        await db.commit()
        return account.id


async def _mail(account_id: uuid.UUID) -> dict[str, uuid.UUID]:
    """Labelled examples, and unlabelled mail for the pass to sort."""
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Mailbox, Message, MessageChunk

    now = datetime.now(UTC)
    ids: dict[str, uuid.UUID] = {}
    async with db_engine.session_factory()() as db:
        for jmap_id, name, role in [
            ("in", "Inbox", "inbox"),
            ("ar", "Archive", "archive"),
            ("se", "Sent", "sent"),
            ("rc", "Receipts", None),
            ("tr", "Travel", None),
        ]:
            db.add(Mailbox(account_id=account_id, jmap_id=jmap_id, name=name, role=role))
        n = 0

        def add(
            key: str, boxes: list[str], sender: str, vector: list[float] | None, age: int
        ) -> None:
            nonlocal n
            n += 1
            m = Message(
                id=uuid.uuid4(),
                account_id=account_id,
                jmap_id=f"m{n}",
                thread_jmap_id=f"t{n}",
                blob_id=f"b{n}",
                mailbox_ids=boxes,
                keywords=[],
                subject=f"{key} subject",
                from_=[{"name": "", "email": sender}],
                to=[{"name": "", "email": "me@example.com"}],
                cc=[],
                bcc=[],
                reply_to=[],
                received_at=now - timedelta(days=age),
                text_indexed_at=now if vector else None,
                embedded_model=MODEL if vector else None,
            )
            db.add(m)
            if vector:
                db.add(
                    MessageChunk(
                        account_id=account_id,
                        message_id=m.id,
                        chunk=0,
                        text=key,
                        model=MODEL,
                        embedding=vector,
                    )
                )
            ids[key] = m.id

        for i in range(4):
            add(f"receipt-example-{i}", ["ar", "rc"], "orders@shop.example", RECEIPT, 400 + i)
            add(f"travel-example-{i}", ["ar", "tr"], "trips@air.example", TRAVEL, 400 + i)
        for i in range(3):
            add(f"new-receipt-{i}", ["in"], f"billing{i}@shop.example", RECEIPT, 10 + i)
        for i in range(2):
            add(f"friend-trip-{i}", ["in"], "friend-ailabox-fixture@gmail.com", TRAVEL, 20 + i)
        add("archived-receipt", ["ar"], "orders@shop.example", RECEIPT, 30)
        add("my-own", ["se"], "me@example.com", RECEIPT, 5)
        add("not-embedded-yet", ["in"], "someone@else.example", None, 50)
        await db.commit()
    return ids


async def test_sort_existing_mail(app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from ailabox.ai import backlog
    from ailabox.api.v1 import sorting
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Message, SortRun, Suggestion

    c = app_client
    account_id = await _setup(c)
    ids = await _mail(account_id)
    sessions = db_engine.session_factory()

    # Without an embedding model there's nothing to compare mail with.
    est = (await c.get("/api/v1/sorting/estimate", params={"scope": "inbox"})).json()
    assert est["embeddings"] is False and est["llm"] is False
    assert est["messages"] == 6 and est["embedded"] == 0  # the 'model' isn't configured
    assert est["labels_ready"] == 2
    r = await c.post("/api/v1/sorting/runs", json={"scope": "inbox"}, headers=_csrf(c))
    assert r.status_code == 409

    async with sessions() as db:
        db.add(SortRun(account_id=account_id, scope="inbox", total=6, use_llm=False))
        await db.commit()

    embedder: Any = FakeEmbedder()
    assert await backlog.run_step(sessions, embedder, None, account_id) == 5
    # The oldest inbox message isn't embedded yet, so the pass waits for the indexer.
    assert await backlog.run_step(sessions, embedder, None, account_id) == 0
    run = (await c.get("/api/v1/sorting/runs/current")).json()
    assert run["status"] == "running" and run["waiting"] is True
    assert (run["processed"], run["suggested"]) == (5, 5)

    async with sessions() as db:  # the indexer reads it: there's no text to embed
        m = await db.get(Message, ids["not-embedded-yet"])
        assert m is not None
        m.text_indexed_at = datetime.now(UTC)
        await db.commit()
    assert await backlog.run_step(sessions, embedder, None, account_id) == 1
    assert await backlog.run_step(sessions, embedder, None, account_id) == 0
    run = (await c.get("/api/v1/sorting/runs/current")).json()
    assert run["status"] == "done" and run["processed"] == 6 and run["suggested"] == 5

    async with sessions() as db:
        rows = (await db.execute(select(Suggestion.message_id))).scalars().all()
    assert ids["archived-receipt"] not in rows and ids["my-own"] not in rows

    groups = (await c.get("/api/v1/sorting/groups")).json()
    assert groups["pending"] == 5
    summary = [(g["label"], g["sender"], g["count"]) for g in groups["groups"]]
    assert summary == [
        ("Receipts", "shop.example", 3),
        ("Travel", "friend-ailabox-fixture@gmail.com", 2),
    ]
    assert len(groups["groups"][0]["samples"]) == 3
    assert groups["groups"][0]["min_confidence"] >= 0.9

    travel, receipts = groups["groups"][1], groups["groups"][0]
    r = await c.post(
        "/api/v1/sorting/groups/decide",
        json={"mailbox_id": travel["mailbox_id"], "sender": travel["sender"], "decision": "reject"},
        headers=_csrf(c),
    )
    assert r.json() == {"changed": 2, "remaining": 0, "rule_hint": None}

    labelled: list[tuple[list[uuid.UUID], uuid.UUID | None]] = []

    async def fake_apply(
        db: Any,
        sm: Any,
        jmap: Any,
        a: Any,
        ja: Any,
        messages: list[Any],
        action: str,
        mailbox_id: uuid.UUID | None = None,
    ) -> int:
        assert action == "add_label"
        labelled.append(([m.id for m in messages], mailbox_id))
        return len(messages)

    monkeypatch.setattr(sorting, "apply_action", fake_apply)
    r = await c.post(
        "/api/v1/sorting/groups/decide",
        json={"mailbox_id": receipts["mailbox_id"], "sender": "shop.example", "decision": "accept"},
        headers=_csrf(c),
    )
    out = r.json()
    assert out["changed"] == 3 and out["remaining"] == 0
    assert out["rule_hint"]["query"] == "from:shop.example"
    assert sorted(labelled[0][0]) == sorted(ids[f"new-receipt-{i}"] for i in range(3))
    assert str(labelled[0][1]) == receipts["mailbox_id"]
    assert (await c.get("/api/v1/sorting/groups")).json() == {"pending": 0, "groups": []}

    # A second pass doesn't revisit mail that already had a suggestion.
    async with sessions() as db:
        db.add(SortRun(account_id=account_id, scope="unlabelled", total=0, use_llm=False))
        await db.commit()
    assert await backlog.run_step(sessions, embedder, None, account_id) == 2
    async with sessions() as db:
        new = (
            (await db.execute(select(Suggestion.message_id).where(Suggestion.status == "pending")))
            .scalars()
            .all()
        )
    assert new == [ids["archived-receipt"]]
