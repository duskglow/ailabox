"""Your verdict on a message's scam score (ailabox/risk/verdict.py, POST .../verdict)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tests.test_stalwart_integration import PASSWORD, _csrf

FOUND = [{"code": "lookalike", "weight": 40, "detail": "The sender's domain looks like another",
          "hard": True}]  # fmt: skip


def test_with_verdict() -> None:
    from ailabox.risk.score import with_verdict

    assert with_verdict("suspicious", None) == "suspicious"
    assert with_verdict("ok", "scam") == "scam"
    assert with_verdict("scam", "ok") == "ok"


@pytest.mark.db
async def test_verdicts(app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from ailabox.api.v1 import mail as mail_api
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, Mailbox, Message, MessageRecord, MessageRisk
    from ailabox.risk import report, scorer
    from ailabox.risk.score import Result

    c = app_client
    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    sessions = db_engine.session_factory()
    now = datetime.now(UTC)
    ids: dict[str, uuid.UUID] = {}
    async with sessions() as db:
        account = await db.scalar(select(Account))
        assert account is not None
        account.jmap_account_id, account.email_address = "acct", "me@home.example"
        aid = account.id
        db.add(Mailbox(account_id=aid, jmap_id="in", name="Inbox", role="inbox"))
        db.add(Mailbox(account_id=aid, jmap_id="sp", name="Spam", role="junk"))
        other = Account(name="Other", email_address="o@else.example")
        db.add(other)
        await db.flush()
        for key, box, risk, owner in [
            ("flagged", "in", ("suspicious", 40, FOUND), aid),
            ("clean", "in", ("ok", 0, []), aid),
            ("injunk", "sp", ("ok", 0, []), aid),
            ("unscored", "in", None, aid),
            ("theirs", "in", None, other.id),
        ]:
            m = Message(
                id=uuid.uuid4(), account_id=owner, jmap_id=key, thread_jmap_id=key, blob_id=key,
                mailbox_ids=[box], subject=key, received_at=now,
                from_=[{"name": "", "email": f"{key}@site.example"}],
                risk_pending=risk is None, to=[], cc=[], bcc=[], reply_to=[], keywords=[],
            )  # fmt: skip
            db.add(m)
            if risk is not None:
                db.add(MessageRisk(message_id=m.id, account_id=owner, level=risk[0],
                                   score=risk[1], reasons=risk[2], checks_version=3))  # fmt: skip
            ids[key] = m.id
        db.add(MessageRecord(message_id=ids["flagged"], account_id=aid, received_at=now,
                             status="classified", catalogue_version=2))  # fmt: skip
        await db.commit()

    moves: list[tuple[str, list[str]]] = []

    async def apply_action(db: Any, sm: Any, jm: Any, a: Any, ja: Any, msgs: Any, action: str,
                           mailbox_id: Any = None) -> int:  # fmt: skip
        moves.append((action, [m.jmap_id for m in msgs]))
        return len(msgs)

    monkeypatch.setattr(mail_api, "apply_action", apply_action)

    async def verdict(key: str, value: str | None) -> Any:
        return await c.post(f"/api/v1/messages/{ids[key]}/verdict", json={"verdict": value},
                            headers=_csrf(c))  # fmt: skip

    async def risk(key: str) -> MessageRisk:
        async with sessions() as db:
            row = await db.get(MessageRisk, ids[key])
            assert row is not None
            return row

    # Not a scam: the warning goes, the checks' findings stay, nothing moves.
    r = await verdict("flagged", "ok")
    assert r.status_code == 200, r.text
    assert r.json() == {"risk": {"level": "ok", "score": 40, "verdict": "ok",
                                 "reasons": [FOUND[0]["detail"]]}, "moved_to_junk": False}  # fmt: skip
    assert moves == []
    async with sessions() as db:
        m = await db.get(Message, ids["flagged"])
        assert m is not None and m.record_pending  # Day View's record is made again
        # Scored again, or the language model's view added: your verdict stands.
        await scorer._store(db, m, Result(70, "scam", FOUND), now)
        await scorer.add_model_view(db, m.id, 0.95, "asks for gift cards")
        await db.commit()
    row = await risk("flagged")
    assert (row.level, row.verdict, row.score) == ("ok", "ok", 65)
    # Withdrawn: back to what the checks say.
    r = await verdict("flagged", None)
    assert r.json()["risk"]["level"] == "scam" and r.json()["risk"]["verdict"] is None
    assert (await risk("flagged")).verdict_at is None

    # A scam the checks missed: flagged, and it goes to Junk.
    r = await verdict("clean", "scam")
    assert r.json() == {"risk": {"level": "scam", "score": 0, "verdict": "scam",
                                 "reasons": ["You reported it as a scam."]},
                        "moved_to_junk": True}  # fmt: skip
    assert moves == [("spam", ["clean"])]
    # Already in Junk: it stays there.
    r = await verdict("injunk", "scam")
    assert r.json()["moved_to_junk"] is False and moves == [("spam", ["clean"])]
    # Not scored yet: the checks fill in the rest later, and keep it.
    r = await verdict("unscored", "scam")
    assert r.json()["risk"]["level"] == "scam"
    async with sessions() as db:
        m = await db.get(Message, ids["unscored"])
        assert m is not None
        await scorer._store(db, m, Result(0, "ok", []), now)
        await db.commit()
    assert (await risk("unscored")).level == "scam"

    # Only your own mail, and only these verdicts.
    assert (await verdict("theirs", "scam")).status_code == 404
    assert (await verdict("clean", "maybe")).status_code == 422

    # The report sets your verdicts beside the checks'.
    lines: list[str] = []
    async with sessions() as db:
        table = await report._verdicts(db, aid, lines.append, 10)
    assert table == {"scam": {"ok": 3}}
    assert any("you: scam, checks: ok" in line for line in lines)
