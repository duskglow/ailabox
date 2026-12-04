"""When the model is unavailable, new mail waits for it instead of missing out on AI."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from ailabox.ai.providers import AIError, OpenAICompatibleLLM
from tests.test_stalwart_integration import PASSWORD

MODEL = "test-embed"


async def test_errors_say_whether_to_retry() -> None:
    def answer(status: int) -> OpenAICompatibleLLM:
        return OpenAICompatibleLLM(
            "http://llm.invalid",
            "m",
            transport=httpx.MockTransport(lambda r: httpx.Response(status, text="no")),
        )

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    for llm, retryable in [
        (answer(503), True),  # overloaded or restarting
        (answer(400), False),  # this request is the problem
        (OpenAICompatibleLLM("http://llm.invalid", "m", transport=httpx.MockTransport(down)), True),
    ]:
        with pytest.raises(AIError) as e:
            await llm.complete_json("s", "p", {"type": "object"})
        assert e.value.retryable is retryable


@pytest.mark.db
async def test_new_mail_waits_for_the_model(app_client: AsyncClient) -> None:
    from ailabox.ai.classify import classify_pending
    from ailabox.config import AISettings, Settings
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, Mailbox, Message, MessageText

    r = await app_client.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201
    sessions = db_engine.session_factory()
    now = datetime.now(UTC)
    ids: dict[str, uuid.UUID] = {}
    async with sessions() as db:
        account = await db.scalar(select(Account))
        assert account is not None
        account.jmap_account_id, account.email_address = "acct", "me@example.com"
        db.add(Mailbox(account_id=account.id, jmap_id="in", name="Inbox", role="inbox"))
        for key, embedded, has_text in [
            ("embedded", True, True),
            ("waiting-for-embedding", False, True),
            ("nothing-to-embed", False, False),
        ]:
            m = Message(
                id=uuid.uuid4(), account_id=account.id, jmap_id=key, thread_jmap_id=key,
                blob_id=key, mailbox_ids=["in"], keywords=[], subject=key,
                from_=[{"name": "", "email": "someone@example.com"}], to=[], cc=[], bcc=[],
                reply_to=[], received_at=now, text_indexed_at=now,
                embedded_model=MODEL if embedded else None, ai_pending=True, risk_pending=False,
            )  # fmt: skip
            db.add(m)
            await db.flush()
            if has_text:
                db.add(MessageText(message_id=m.id, text=f"Invented text of {key}."))
            ids[key] = m.id
        await db.commit()
        account_id = account.id

    class Embedder:
        model = MODEL

    class LLM:
        def __init__(self, error: AIError | None) -> None:
            self.error, self.asked = error, 0

        async def complete_json(self, *a: Any, **k: Any) -> dict[str, Any]:
            self.asked += 1
            if self.error:
                raise self.error
            # A digest makes the classifier write to the message before it looks up the
            # sender, which once tripped over a lazily reloaded column.
            return {"kind": "personal", "label": "none", "label_confidence": 0,
                    "label_reason": "", "needs_reply": True,
                    "needs_reply_reason": "A question for you.",
                    "digest": "Someone asks a question."}  # fmt: skip

    settings = Settings(ai=AISettings(llm_classification=True))  # type: ignore[call-arg]

    async def pending() -> set[str]:
        async with sessions() as db:
            rows = await db.scalars(select(Message).where(Message.ai_pending.is_(True)))
            return {m.jmap_id for m in rows}

    async def run(llm: Any) -> int:
        emb: Any = Embedder()
        return await classify_pending(None, sessions, settings, emb, llm, account_id, "acct")  # type: ignore[arg-type]

    # The model is down: nothing goes ahead without it.
    down = LLM(AIError("Couldn't reach it", retryable=True))
    assert await run(down) == 0 and down.asked == 1
    assert await pending() == {"embedded", "waiting-for-embedding", "nothing-to-embed"}

    # Back up: everything ready is done; the message still being embedded keeps waiting.
    up = LLM(None)
    assert await run(up) == 2
    assert await pending() == {"waiting-for-embedding"}
    async with sessions() as db:
        done = await db.get(Message, ids["embedded"])
        assert done is not None and "needs-reply" in done.ai_tags
        assert done.ai_kind == "personal"

    # A request the model rejects isn't retried forever.
    async with sessions() as db:
        m = await db.get(Message, ids["waiting-for-embedding"])
        assert m is not None
        m.embedded_model = MODEL
        await db.commit()
    assert await run(LLM(AIError("Bad request", retryable=False))) == 1
    assert await pending() == set()
