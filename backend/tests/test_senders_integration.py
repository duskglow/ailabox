"""Senders: grouping invented mail by sender, deciding, filing in batches, and applying
decisions to new mail. Database only; the mail server is faked."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tests.test_stalwart_integration import PASSWORD, _csrf

pytestmark = [pytest.mark.db]


class FakeJmap:
    """Creates labels; the mail actions themselves are patched out."""

    async def call(self, method: str, args: dict[str, Any], using: Any = None) -> dict[str, Any]:
        assert method == "Mailbox/set"
        return {"created": {k: {"id": f"made-{k}"} for k in args["create"]}}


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


async def _mail(account_id: uuid.UUID) -> None:
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Mailbox, Message

    now = datetime.now(UTC)
    async with db_engine.session_factory()() as db:
        for jmap_id, name, role in [
            ("in", "Inbox", "inbox"),
            ("ar", "Archive", "archive"),
            ("se", "Sent", "sent"),
            ("jk", "Spam", "junk"),
        ]:
            db.add(Mailbox(account_id=account_id, jmap_id=jmap_id, name=name, role=role))
        n = 0

        def add(
            sender: str,
            boxes: list[str],
            seen: bool,
            to: str = "me@example.com",
            list_id: str | None = None,
        ) -> None:
            nonlocal n
            n += 1
            db.add(
                Message(
                    id=uuid.uuid4(),
                    account_id=account_id,
                    jmap_id=f"m{n}",
                    thread_jmap_id=f"t{n}",
                    blob_id=f"b{n}",
                    mailbox_ids=boxes,
                    keywords=[],
                    subject=f"Message {n} from {sender}",
                    from_=[{"name": "", "email": sender}],
                    to=[{"name": "", "email": to}],
                    cc=[],
                    bcc=[],
                    reply_to=[],
                    received_at=now - timedelta(hours=n),
                    is_seen=seen,
                    list_id=list_id,
                )
            )

        for i in range(5):
            add(f"deals{i % 2}@Shop.Example", ["in"], False, list_id="<deals.shop.example>")
        add("orders@shop.example", ["in"], True)
        for _ in range(3):
            add("friend-ailabox-fixture@gmail.com", ["in"], True)
        add("other-ailabox-fixture@gmail.com", ["ar"], False)
        add("me@example.com", ["se"], True, to="friend-ailabox-fixture@gmail.com")  # my own mail
        add("spammy@junk.example", ["in"], False)
        await db.commit()


async def test_senders(app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from ailabox import senders
    from ailabox.api.v1 import mail as mail_api
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Message, SenderDecision

    c = app_client
    account_id = await _setup(c)
    await _mail(account_id)
    sessions = db_engine.session_factory()

    r = await c.get("/api/v1/senders")
    assert r.status_code == 200, r.text
    out = r.json()
    rows = {s["key"]: s for s in out["senders"]}
    assert [s["key"] for s in out["senders"]] == [
        "shop.example", "friend-ailabox-fixture@gmail.com", "junk.example", "other-ailabox-fixture@gmail.com"
    ]  # fmt: skip
    assert out["total"] == 4 and out["messages"] == 11  # not my own sent mail
    shop = rows["shop.example"]
    assert (shop["count"], shop["unread"], shop["in_inbox"], shop["addresses"]) == (6, 5, 6, 3)
    assert shop["on_list"] and shop["unsubscribe_message_id"] and not shop["replied"]
    assert rows["friend-ailabox-fixture@gmail.com"]["replied"] is True
    by_address = (await c.get("/api/v1/senders", params={"by": "address"})).json()
    assert by_address["total"] == 6

    # File the shop's mail as low priority, two messages per batch, but keep orders@.
    calls: list[tuple[str, list[str], Any]] = []

    async def fake_apply(db: Any, sm: Any, jmap: Any, a: Any, ja: Any, messages: list[Any],
                         action: str, mailbox_id: uuid.UUID | None = None) -> int:  # fmt: skip
        from ailabox.db.models import Mailbox

        target = (await db.get(Mailbox, mailbox_id)).jmap_id if mailbox_id else None
        for m in messages:
            row = await db.get(Message, m.id)
            boxes = list(row.mailbox_ids)
            if action == "add_label":
                boxes.append(target)
            elif action == "archive":
                boxes = [b for b in boxes if b != "in"] + ["ar"]
            elif action == "spam":
                boxes = ["jk"]
            row.mailbox_ids = boxes
        await db.commit()
        calls.append((action, [m.subject for m in messages], mailbox_id))
        return len(messages)

    monkeypatch.setattr(senders, "apply_action", fake_apply)
    monkeypatch.setattr(senders, "BATCH", 2)

    async def fake_jmap() -> FakeJmap:
        return FakeJmap()

    c._transport.app.dependency_overrides[mail_api.get_jmap] = fake_jmap  # type: ignore[attr-defined]

    r = await c.post(
        "/api/v1/senders/decide", json={"key": "orders@shop.example", "decision": "keep"},
        headers=_csrf(c),
    )  # fmt: skip
    assert r.json() == {"changed": 0, "remaining": 0}
    rounds = []
    while True:
        r = await c.post(
            "/api/v1/senders/decide", json={"key": "Shop.Example", "decision": "low"},
            headers=_csrf(c),
        )  # fmt: skip
        assert r.status_code == 200, r.text
        rounds.append(r.json())
        if r.json()["remaining"] == 0:
            break
    assert rounds == [
        {"changed": 2, "remaining": 3},
        {"changed": 2, "remaining": 1},
        {"changed": 1, "remaining": 0},
    ]
    async with sessions() as db:
        filed = {
            m.sender_email: m.mailbox_ids
            for m in await db.scalars(
                select(Message).where(Message.sender_domain == "shop.example")
            )
        }
    assert filed["deals0@shop.example"] == ["made-l", "ar"]
    assert filed["orders@shop.example"] == ["in"]  # kept: its own decision wins

    # Undecided view no longer lists the shop; the low view does.
    keys = [s["key"] for s in (await c.get("/api/v1/senders")).json()["senders"]]
    assert "shop.example" not in keys
    low = (await c.get("/api/v1/senders", params={"show": "low"})).json()["senders"]
    assert [s["key"] for s in low] == ["shop.example"]

    # Spam.
    r = await c.post(
        "/api/v1/senders/decide", json={"key": "junk.example", "decision": "spam"},
        headers=_csrf(c),
    )  # fmt: skip
    assert r.json() == {"changed": 1, "remaining": 0}

    # New mail from decided senders is filed as it arrives, after rules.
    async with sessions() as db:
        new = [
            Message(
                id=uuid.uuid4(),
                account_id=account_id,
                jmap_id=f"new{i}",
                thread_jmap_id=f"nt{i}",
                blob_id=f"nb{i}",
                mailbox_ids=["in"],
                keywords=[],
                subject=f"New {sender}",
                from_=[{"name": "", "email": sender}],
                to=[{"name": "", "email": "me@example.com"}],
                cc=[],
                bcc=[],
                reply_to=[],
                received_at=datetime.now(UTC),
            )
            for i, sender in enumerate(
                ["deals9@shop.example", "orders@shop.example", "x@junk.example", "a@new.example"]
            )
        ]
        db.add_all(new)
        await db.commit()
        calls.clear()
        filed_now = await senders.apply_to_new(
            db,
            sessions,
            FakeJmap(),
            account_id,
            "acct",
            [m.id for m in new],  # type: ignore[arg-type]
        )
    assert filed_now == 2
    assert sorted((a, s) for a, subjects, _ in calls for s in subjects) == [
        ("add_label", "New deals9@shop.example"),
        ("archive", "New deals9@shop.example"),
        ("spam", "New x@junk.example"),
    ]

    # Categories: requested through the API, filled in by the worker.
    r = await c.post(
        "/api/v1/senders/categorize",
        json={"keys": ["friend-ailabox-fixture@gmail.com"]},
        headers=_csrf(c),
    )
    assert r.status_code == 409  # the test settings have no language model

    async with sessions() as db:
        await senders.request_categories(
            db, account_id, ["friend-ailabox-fixture@gmail.com", "nobody.example"]
        )

    class FakeLLM:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        async def complete_json(self, system: str, prompt: str, schema: Any,
                                max_tokens: int = 0) -> dict[str, Any]:  # fmt: skip
            self.prompts.append(prompt)
            return {"category": "personal", "reason": "A person writing directly."}

    llm: Any = FakeLLM()
    assert await senders.categorize_pending(sessions, llm, account_id) == 2
    assert len(llm.prompts) == 1 and "friend-ailabox-fixture@gmail.com" in llm.prompts[0]
    async with sessions() as db:
        row = await db.get(SenderDecision, (account_id, "friend-ailabox-fixture@gmail.com"))
        assert row is not None and row.category == "personal" and not row.category_pending
    friend = next(
        s
        for s in (await c.get("/api/v1/senders")).json()["senders"]
        if s["key"] == "friend-ailabox-fixture@gmail.com"
    )
    assert friend["category"] == "personal" and friend["decision"] is None
