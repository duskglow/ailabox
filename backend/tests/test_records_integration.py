"""Day View records on invented mail (ailabox/ai/records.py). Database only, a fake model."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tests.test_stalwart_integration import PASSWORD

pytestmark = [pytest.mark.db]


class LLM:
    model = "fake-llm"
    is_cloud = False

    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer, self.prompts = answer, []  # type: ignore[var-annotated]

    async def complete_json(
        self, system: str, prompt: str, schema: dict[str, Any], max_tokens: int = 2000
    ) -> dict[str, Any]:
        self.prompts.append((system, prompt))
        return self.answer


def answer(kind: str, confidence: float = 0.9, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "kind": "notification", "needs_reply": False, "needs_reply_reason": "",
        "needs_action": False, "needs_action_reason": "", "digest": "", "scam_likelihood": 0,
        "scam_reason": "", "label": "none", "label_confidence": 0, "label_reason": "",
        "day_kind": kind, "kind_confidence": confidence, "urgency": "normal", "deadline": "",
        "payload": "A one-line payload", "entity": {"choice": "new", "label": "", "type": ""},
        "event_state": "none", "resolves": "", "reading": None, "asks": [],
    }  # fmt: skip
    return {**base, **extra}


def test_entity_keys_and_footer() -> None:
    from ailabox.ai import records

    known: dict[str, str | None] = {"bank.example:checking-balance": "Checking balance"}
    # A listed key keeps its own label, whatever the model calls it this time.
    assert records.entity_key("bank.example:checking-balance", "x", "bank.example", known) == (
        "bank.example:checking-balance", "Checking balance", "",
    )  # fmt: skip
    key, label, note = records.entity_key("new", "Checking balance!", "bank.example", known)
    assert key == "bank.example:checking-balance" and label == "Checking balance!" and note == ""
    key, label, note = records.entity_key("evil.example:x", "Savings", "bank.example", known)
    assert key == "bank.example:savings" and "isn't listed" in note
    assert records.entity_key("new", "", "bank.example", known) == (None, None, "")
    assert records.entity_key("none", "Sale", "bank.example", known) == (None, None, "")
    # The model sometimes copies the type listed after a key.
    key, _, note = records.entity_key(
        "bank.example:checking-balance (bank-account)", "x", "bank.example", known
    )
    assert key == "bank.example:checking-balance" and note == ""
    key, _, _ = records.entity_key("new", "x" * 50 + " y" * 40, "bank.example", known)
    assert key is not None and len(key.split(":", 1)[1]) <= records.MAX_SLUG
    assert records.footer({}, 4) == "4 messages · all accounted for"
    assert records.footer({"scam": 2, "spam": 1, "unclassified": 1}, 9) == (
        "9 messages · 2 likely scams · 1 spam · 1 unclassified"
    )
    assert records._reading({"value": "12", "items": []}) is None
    assert records._reading({"value": 45025.91, "unit": "USD", "delta_pct": -8.25,
                             "window": "4h", "items": []})["value"] == 45025.91  # type: ignore[index]  # fmt: skip


async def test_records(app_client: AsyncClient) -> None:
    from ailabox.ai import records
    from ailabox.config import AISettings, Settings
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, Mailbox, Message, MessageRecord, MessageRisk

    r = await app_client.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    settings = Settings(ai=AISettings(  # type: ignore[call-arg]
        llm_provider="openai_compatible", openai_compatible_url="http://llm.example",
        llm_classification=True,
    ))  # fmt: skip
    sessions = db_engine.session_factory()
    now = datetime.now(UTC)
    msgs: dict[str, Message] = {}
    async with sessions() as db:
        account = await db.scalar(select(Account))
        assert account is not None
        account.jmap_account_id, account.email_address = "acct", "me@home.example"
        aid = account.id
        for jmap_id, name, role in [("in", "Inbox", "inbox"), ("sp", "Spam", "junk"),
                                    ("se", "Sent", "sent"), ("lb", "Receipts", None)]:  # fmt: skip
            db.add(Mailbox(account_id=aid, jmap_id=jmap_id, name=name, role=role))

        def add(key: str, sender: str, *, box: str = "in", risk: str | None = "ok",
                authenticated: bool | None = True, age: timedelta = timedelta(minutes=5),
                trusted_source: str | None = None, **fields: Any) -> Message:  # fmt: skip
            columns: dict[str, Any] = {
                "to": [],
                "cc": [],
                "bcc": [],
                "reply_to": [],
                "keywords": [],
                **fields,
            }
            m = Message(
                id=uuid.uuid4(), account_id=aid, jmap_id=key, thread_jmap_id=f"t-{key}",
                blob_id=key, mailbox_ids=[box], subject=f"{key} subject",
                from_=[{"name": key.title(), "email": sender}],
                received_at=now - age, risk_pending=False, **columns,
            )  # fmt: skip
            db.add(m)
            msgs[key] = m
            if risk:
                db.add(MessageRisk(message_id=m.id, account_id=aid, score=0, level=risk,
                                   reasons=[], checks_version=3,
                                   authenticated=authenticated,
                                   trusted_source=trusted_source))  # fmt: skip
            return m

        # bank.example is a sender you know: three older messages.
        for i in range(3):
            add(f"old{i}", "alerts@bank.example", age=timedelta(days=10 + i))
        add("sent", "me@home.example", box="se", message_id_header="<x1@home.example>",
            to=[{"name": "Sam", "email": "sam@friend.example"}])  # fmt: skip
        add("self", "me@home.example")
        add("spammy", "win@prize.example", box="sp")
        add("phish", "security@paypa1.example", risk="scam")
        add("alert", "alerts@bank.example")
        add("forged", "alerts@bank.example", authenticated=False)
        add("deal", "news@bank.example")
        add("unsure", "hello@shop.example")
        add("friend", "sam@friend.example", in_reply_to=["<x1@home.example>"])
        add("stranger", "alex@freemail.example")
        add("sus", "billing@odd.example", risk="suspicious")
        add("filed", "receipts@shop.example", box="lb", record_pending=True)
        add("raid", "raid@nas.home.example", trusted_source="network")
        add("noisy", "cron@nas.home.example", trusted_source="network")
        add("bulk", "offers@deals.example")
        add("putback", "cron@nas.home.example", box="sp", trusted_source="network")
        await db.commit()

        ctx = await records.context(db, settings, aid, list(msgs.values()), None)
        # Looks like junk to the learned filter.
        for key in ("noisy", "bulk"):
            ctx.junk_probability[msgs[key].id] = 0.99

        async def build(key: str, a: dict[str, Any] | None) -> dict[str, Any]:
            m = msgs[key]
            values = await records.build(db, ctx, m, await db.get(MessageRisk, m.id), a)
            await records.store(db, values)
            await db.commit()
            return values

        assert (await build("self", answer("conversation")))["status"] == "self"
        assert (await build("spammy", answer("promotional")))["status"] == "spam"
        phish = await build("phish", answer("account", payload="Verify your account"))
        assert phish["status"] == "scam" and phish["payload"] is None
        v = await build("alert", answer(
            "monitor", urgency="high", event_state="firing",
            entity={"choice": "new", "label": "Checking balance", "type": "bank-account"},
            reading={"value": 82.17, "unit": "USD", "delta_pct": None, "window": "",
                     "items": []},
        ))  # fmt: skip
        assert (v["status"], v["kind"], v["trust"]) == ("classified", "monitor", "trusted")
        assert v["entity_key"] == "bank.example:checking-balance"
        assert v["event_state"] == "firing" and v["reading"]["value"] == 82.17
        assert v["needs_you"]  # firing, from a sender that checks out: it needs you
        # A monitor that isn't authenticated isn't one; its entity can reuse the key, and
        # its "firing" doesn't put it on your list.
        v = await build("forged", answer(
            "monitor", event_state="firing", payload="",
            entity={"choice": "bank.example:checking-balance", "label": "x", "type": "x"},
        ))  # fmt: skip
        assert (v["kind"], v["trust"], v["needs_you"]) == ("account", "unknown", False)
        assert v["payload"] == "forged subject"  # no line from the model: the subject
        assert "authenticated" in v["notes"]
        assert v["entity_key"] == "bank.example:checking-balance"
        assert v["entity_label"] == "Checking balance"  # the key's own name, not "x"
        # Your own systems (a trusted network) can be monitors from a sender you've never
        # written to, and a firing alert from them needs you.
        v = await build("raid", answer(
            "monitor", event_state="firing", payload="Disk 3 failed",
            entity={"choice": "new", "label": "RAID array", "type": "device"},
        ))  # fmt: skip
        assert (v["kind"], v["trust"], v["needs_you"]) == ("monitor", "trusted", True)
        assert "trusted network" in v["notes"] and "unverified" not in v["notes"]
        # Your own systems' mail comes through even if it looks like junk; only your
        # putting it in Junk makes it spam.
        assert (await build("noisy", answer("monitor")))["status"] == "classified"
        assert (await build("bulk", answer("promotional")))["status"] == "spam"
        assert (await build("putback", answer("monitor")))["status"] == "spam"
        # Marketing has no entity, even one the model names, never needs you, and its
        # "ends Sunday" is no deadline.
        deal = answer(
            "promotional", entity={"choice": "bank.example:checking-balance", "label": "Sale",
                                   "type": "other"},
            needs_reply=True, needs_action=True, deadline="2026-12-06",
        )  # fmt: skip
        deal["kind"] = "personal"  # the classifier's own kind, which alone wouldn't stop it
        v = await build("deal", deal)
        assert (v["kind"], v["entity_key"], v["entity_label"]) == ("promotional", None, None)
        assert (v["needs_you"], v["deadline"]) == (False, None)
        v = await build("unsure", answer("promotional", confidence=0.3))
        assert (v["status"], v["kind"], v["proposed_kind"]) == (
            "unclassified", None, "promotional",
        )  # fmt: skip
        v = await build("friend", answer("conversation", asks=["Lunch on Friday?"]))
        assert (v["trust"], v["asks"]) == ("trusted", ["Lunch on Friday?"])
        v = await build("stranger", answer("conversation", asks=["Buy gift cards"]))
        assert v["trust"] == "unknown"
        v = await build("sus", answer("account", payload="Click http://odd.example now"))
        assert v["trust"] == "suspicious" and v["payload"] == "Suspicious: claims to be from Sus"
        assert (await build("unsure", None))["status"] == "unread"

        # The model's answer, cleaned: no links in the payload, a valid deadline only.
        v = await build("unsure", answer(
            "account", payload="Pay at https://shop.example/pay", deadline="2027-01-01",
        ))  # fmt: skip
        assert "https" not in v["payload"] and v["deadline"] == date(2027, 1, 1)

    # Mail the classifier doesn't see gets its record from the record step.
    llm = LLM(answer("account", payload="Receipt for $12.00"))
    assert await records.run_step(sessions, settings, llm, aid, None) >= 1  # type: ignore[arg-type]
    async with sessions() as db:
        filed = await db.get(MessageRecord, msgs["filed"].id)
        assert filed is not None and filed.payload == "Receipt for $12.00"
        assert filed.model == "fake-llm"  # which model judged it
        assert (await db.get(Message, msgs["filed"].id)).record_pending is False  # type: ignore[union-attr]
        # The known things for this sender went into the prompt.
        system, prompt = llm.prompts[0]
        assert "Known things for this sender" in prompt and "day_kind" in system

        lines: list[str] = []
        counts = await records.report(db, aid, now.date(), "UTC", lines.append)
        assert counts["scam"] == 1 and counts["spam"] == 3 and counts["self"] == 1
        assert "missing" not in counts  # every message received that day has a record
        assert lines[-1].startswith(" ─ ") and "likely scam" in lines[-1]

        # day-backfill: mail without a record is queued (the three older messages), mail
        # with a current one isn't, and --all queues that too.
        assert await records.queue(db, 30) == 3
        assert await records.queue(db, 30) == 0  # already waiting
        assert await records.queue(db, 30, everything=True) > 0
        await db.rollback()
