"""The Today briefing on invented mail. Database only; no mail server or real model."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from ailabox.ai.providers import AIError
from tests.test_stalwart_integration import PASSWORD, _csrf

pytestmark = [pytest.mark.db]


def midday_zone() -> str:
    """A time zone where it's around noon now, so 'today' doesn't flip mid-test."""
    offset = 12 - datetime.now(UTC).hour  # hours ahead of UTC
    offset = max(-12, min(14, offset))
    return f"Etc/GMT{-offset:+d}"  # Etc/GMT-5 is UTC+5


class LLM:
    model = "fake-llm"
    is_cloud = False

    def __init__(self, answer: dict[str, Any] | None = None, error: AIError | None = None):
        self.answer, self.error, self.prompts = answer, error, []  # type: ignore[var-annotated]

    async def complete_json(
        self, system: str, prompt: str, schema: dict[str, Any], max_tokens: int = 2000
    ) -> dict[str, Any]:
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        assert self.answer is not None
        return self.answer


def test_day_bounds() -> None:
    from ailabox.brief import day_bounds

    now = datetime(2026, 3, 1, 2, 30, tzinfo=UTC)
    day, start, end = day_bounds("America/New_York", now)  # still Feb 28 there
    assert str(day) == "2026-02-28"
    assert start.astimezone(UTC) == datetime(2026, 2, 28, 5, 0, tzinfo=UTC)
    assert end - start == timedelta(days=1)
    assert day_bounds("Not/AZone", now)[0] == now.date()  # unknown zones fall back to UTC


async def test_today(app_client: AsyncClient) -> None:
    from ailabox import brief
    from ailabox.config import AISettings, Settings
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, Mailbox, Message, MessageRisk, SenderDecision

    c = app_client
    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    tz = midday_zone()
    sessions = db_engine.session_factory()
    now = datetime.now(UTC)
    ids: dict[str, uuid.UUID] = {}
    async with sessions() as db:
        account = await db.scalar(select(Account))
        assert account is not None
        account.jmap_account_id, account.email_address = "acct", "me@example.com"
        account_id = account.id
        for jmap_id, name, role in [("in", "Inbox", "inbox"), ("sp", "Spam", "junk"),
                                    ("se", "Sent", "sent")]:  # fmt: skip
            db.add(Mailbox(account_id=account_id, jmap_id=jmap_id, name=name, role=role))

        def add(key: str, *, box: str = "in", age: timedelta = timedelta(minutes=5),
                digest: str | None = None, tags: list[str] | None = None,
                list_id: str | None = None, seen: bool = True, risk: str | None = None,
                kind: str | None = None, domain: str = "example.com") -> None:  # fmt: skip
            m = Message(
                id=uuid.uuid4(), account_id=account_id, jmap_id=key, thread_jmap_id=f"t-{key}",
                blob_id=key, mailbox_ids=[box], keywords=["$seen"] if seen else [],
                is_seen=seen, subject=f"{key} subject",
                from_=[{"name": key.title(), "email": f"{key}@{domain}"}], to=[], cc=[],
                bcc=[], reply_to=[], received_at=now - age, ai_digest=digest, ai_kind=kind,
                ai_tags=tags or [], list_id=list_id, risk_pending=False,
            )  # fmt: skip
            db.add(m)
            ids[key] = m.id
            if risk:
                db.add(MessageRisk(message_id=m.id, account_id=account_id, score=80, level=risk,
                                   reasons=[{"code": "link_lookalike", "weight": 40,
                                             "detail": "Looks like a bank.", "hard": True}],
                                   checks_version=1))  # fmt: skip

        add("jo", digest="Jo asks whether the report can be ready by Friday.",
            tags=["needs-reply"])  # fmt: skip
        add("dentist", digest="The dentist confirms Tuesday's appointment.")
        add("news", list_id="news.example.com", digest="A weekly newsletter.")
        # Promotions without a List-Id: the model's kind keeps them out of the summary,
        # unless you keep that sender.
        add("sale", digest="A shop offers 60% off tonight.", kind="marketing",
            domain="shop.example.net")  # fmt: skip
        add("kept", kind="marketing",
            domain="kept.example.net")  # fmt: skip
        db.add(SenderDecision(account_id=account_id, key="kept.example.net", decision="keep"))
        add("spammer", box="sp")
        add("phish", risk="scam", digest=None)
        add("landlord", age=timedelta(days=5), tags=["needs-action"],
            digest="The landlord says the lease renewal must be signed by the 15th.")  # fmt: skip
        add("ancient", age=timedelta(days=30), tags=["needs-reply"], digest="Old question.")
        add("unread", age=timedelta(days=2), seen=False)
        # Tagged by the model, but the scam checks doubt it: never on Needs you.
        add("doubtful", tags=["needs-action"], risk="suspicious")
        # Sent from your own second domain: trusted by the link checks from the start.
        db.add(Message(
            id=uuid.uuid4(), account_id=account_id, jmap_id="mine", thread_jmap_id="t-mine",
            blob_id="mine", mailbox_ids=["se"], keywords=["$seen"], is_seen=True,
            subject="sent", from_=[{"name": "Me", "email": "me@home.example.org"}], to=[],
            cc=[], bcc=[], reply_to=[], received_at=now - timedelta(days=3), risk_pending=False,
        ))  # fmt: skip
        await db.commit()

    from ailabox.risk import history

    async with sessions() as db:
        known = await history.known_domains(db, account_id)
    assert {"example.com", "example.org"} <= known.domains
    assert known.lookalike_of("examp1e.com") == "example.com"

    settings = Settings(ai=AISettings(llm_classification=True))  # type: ignore[call-arg]
    llm = LLM(
        {
            "paragraphs": [
                {"sentences": [
                    {"text": "Jo asks about the report.", "refs": [1, 2]},
                    {"text": "Invented sentence about nothing.", "refs": [99]},
                    {"text": "No refs at all.", "refs": []},
                    {"text": "See https://evil.example/ now.", "refs": [2]},
                ]},
                {"sentences": [{"text": "Still waiting on you: the lease.", "refs": [3]}]},
            ]
        }
    )  # fmt: skip

    # Nobody has opened Today yet: nothing to write (we don't know their time zone).
    assert await brief.refresh(sessions, settings, llm, account_id) == 0

    r = await c.get("/api/v1/today", params={"tz": tz})
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["disclaimer"].startswith("Ailabox takes common-sense steps")
    assert {i["subject"] for i in t["needs_you"]} == {"jo subject", "landlord subject"}
    assert next(i for i in t["needs_you"] if i["subject"] == "landlord subject")["carried"]
    assert t["needs_you_older"] == 1
    assert {i["subject"] for i in t["mail"]} == {
        "jo subject",
        "dentist subject",
        "doubtful subject",
        "kept subject",
    }
    assert [s["key"] for s in t["subscriptions"]] == ["example.com", "shop.example.net"]
    assert (t["junk"], t["scams_hidden"], t["scams"]) == (1, 1, [])
    assert t["earlier_unseen"] == 1
    assert t["summary"] == []

    # The model is down: the summary waits, and says so.
    down = LLM(error=AIError("Couldn't reach it", retryable=True))
    assert await brief.refresh(sessions, settings, down, account_id) == 0
    assert down.prompts and "phish" not in down.prompts[0] and "Old question" not in down.prompts[0]
    assert "STILL OPEN" in down.prompts[0] and "60% off" not in down.prompts[0]

    # Back up: only sentences pointing at real notes survive, without links.
    assert await brief.refresh(sessions, settings, llm, account_id) == 1
    r = await c.get("/api/v1/today", params={"tz": tz})
    t = r.json()
    assert t["summary_status"] == "ready"
    sentences = [s for p in t["summary"] for s in p["sentences"]]
    assert [s["text"] for s in sentences] == [
        "Jo asks about the report.",
        "See [link] now.",
        "Still waiting on you: the lease.",
    ]
    referenced = {ref["id"] for s in sentences for ref in s["refs"]}
    assert referenced == {str(ids["jo"]), str(ids["dentist"]), str(ids["landlord"])}
    # Nothing changed: not rewritten.
    assert await brief.refresh(sessions, settings, llm, account_id) == 0

    # Done takes it off Needs you.
    r = await c.post(
        "/api/v1/today/done", json={"message_id": str(ids["landlord"])}, headers=_csrf(c)
    )
    assert r.status_code == 204, r.text
    t = (await c.get("/api/v1/today", params={"tz": tz})).json()
    assert {i["subject"] for i in t["needs_you"]} == {"jo subject"}

    # Seen: what arrived before is no longer new.
    r = await c.post("/api/v1/today/seen", json={"tz": tz}, headers=_csrf(c))
    assert r.status_code == 204
    r = await c.post("/api/v1/today/seen", json={"tz": tz}, headers=_csrf(c))
    t = (await c.get("/api/v1/today", params={"tz": tz})).json()
    assert not any(i["new"] for i in t["mail"])

    # Showing scams instead of hiding them.
    settings.ai.today_hide_scams = False
    async with sessions() as db:
        s = await brief.sections(db, settings, account_id, tz, None)
    assert [i.subject for i in s.scams_shown] == ["phish subject"]
    assert s.scams_shown[0].risk_reasons == ["Looks like a bank."]
