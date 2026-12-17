"""Your verdict on a message: "scam" (it is one) or "ok" (it isn't), or none.

A verdict decides the message's level wherever it's shown (the warning, Today, Day View,
``risk:`` searches), and outlasts scoring again. The checks' own score and findings are
kept beside it, so ``ailabox risk-report`` can show where they and you disagree: the
examples the checks are tuned against.
"""

from __future__ import annotations

from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox.db.models import Message, MessageRecord, MessageRisk, utcnow
from ailabox.risk.score import combine, with_verdict

Verdict = Literal["scam", "ok"]

YOURS = "You reported it as a scam."


async def set_verdict(db: AsyncSession, message: Message, verdict: Verdict | None) -> MessageRisk:
    """Record (or, with None, withdraw) your verdict. The caller commits."""
    now = utcnow() if verdict else None
    # Mail not scored yet gets a row now; the checks fill in the rest later and keep
    # the verdict (ailabox/risk/scorer.py).
    new = {"message_id": message.id, "account_id": message.account_id, "score": 0,
           "level": "ok", "reasons": [], "checks_version": 0}  # fmt: skip
    await db.execute(
        insert(MessageRisk)
        .values(**new, verdict=verdict, verdict_at=now)
        .on_conflict_do_update(
            index_elements=["message_id"], set_={"verdict": verdict, "verdict_at": now}
        )
    )
    row = await db.get(MessageRisk, message.id, populate_existing=True)
    assert row is not None
    row.level = with_verdict(combine(row.reasons).level, verdict)
    # Day View's record says whether it's a scam: make it again.
    await db.execute(
        update(Message)
        .where(Message.id == message.id, Message.id.in_(select(MessageRecord.message_id)))
        .values(record_pending=True)
    )
    return row
