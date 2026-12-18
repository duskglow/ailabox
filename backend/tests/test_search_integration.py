"""End-to-end search against a real Stalwart server and PostgreSQL with pgvector."""

from __future__ import annotations

import re
from typing import Any

import pytest
from httpx import AsyncClient

from ailabox.jmap.client import JmapClient
from tests.test_stalwart_integration import PASSWORD, _csrf, stalwart_account

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]

# A toy embedding: each dimension is a concept, and words map onto concepts. Enough to
# check that semantic search finds mail that shares meaning but not words.
CONCEPTS = [
    {"receipt", "invoice", "order", "bill", "purchase", "paid"},
    {"lunch", "dinner", "food", "eat", "noon"},
    {"news", "digest", "weekly", "newsletter"},
    {"friday", "saturday", "weekend"},
]


class FakeEmbedder:
    model = "fake-concepts"

    async def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        out = []
        for t in texts:
            words = set(re.findall(r"[a-z]+", t.lower()))
            vec = [1.0 if words & c else 0.0 for c in CONCEPTS] + [0.05]
            out.append(vec)
        return out


class FakeLLM:
    model = "fake-llm"
    is_cloud = True

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def complete_json(
        self, system: str, prompt: str, schema: dict[str, Any], max_tokens: int = 2000
    ) -> dict[str, Any]:
        self.prompts.append(prompt)
        if "query" in schema["properties"]:
            return {"query": "from:ann lunch", "explanation": "Mail from Ann about lunch."}
        numbers = [int(n) for n in re.findall(r"^\[(\d+)\].*$", prompt, re.M)]
        receipt = next(n for n in numbers if "Your receipt" in prompt.split(f"[{n}]", 1)[1][:400])
        return {"answer": f"You bought something from Example Shop [{receipt}].",
                "sources": [receipt], "found": True}  # fmt: skip


async def test_search(
    app_client: AsyncClient,
    stalwart_account: tuple[JmapClient, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ailabox.api.v1 import search as search_api
    from ailabox.config import Settings
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account
    from ailabox.search.indexer import Indexer
    from ailabox.sync.engine import AccountSync

    embedder, llm = FakeEmbedder(), FakeLLM()
    monkeypatch.setattr(search_api, "_ai", lambda ai: (embedder, llm))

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
    sessions = db_engine.session_factory()
    await AccountSync(jmap, sessions, account.id, jmap_account).sync()

    # Before indexing, plain words still match subjects.
    r = (await c.get("/api/v1/search", params={"q": "receipt"})).json()
    assert [i["subject"] for i in r["items"]] == ["Your receipt"]

    indexer = Indexer(jmap, sessions, Settings(), embedder)  # type: ignore[arg-type]
    while await indexer.index_text(account.id, jmap_account):
        pass
    while await indexer.embed(account.id):
        pass

    status = (await c.get("/api/v1/search/status")).json()
    assert status["total"] == status["text_indexed"] == status["embedded"] == 4

    async def subjects(q: str, **extra: str) -> list[str]:
        resp = await c.get("/api/v1/search", params={"q": q, **extra})
        assert resp.status_code == 200, resp.text
        return [i["subject"] for i in resp.json()["items"]]

    # Body text, phrases, fields.
    assert await subjects('"noon works"') == ["Re: Lunch on Friday?"]
    assert await subjects("thanks") == ["Your receipt"]  # only in the HTML part
    # Stop words ("the", "on") are left out instead of emptying the search.
    assert await subjects("thanks the") == ["Your receipt"]
    assert await subjects("thanks -the") == ["Your receipt"]
    assert await subjects("noon works on") == ["Re: Lunch on Friday?"]
    assert await subjects("from:ann") == ["Re: Lunch on Friday?"]
    assert await subjects("has:attachment") == ["Your receipt"]
    assert await subjects("filename:pdf") == ["Your receipt"]
    assert await subjects("list:news") == ["Weekly digest"]
    assert await subjects("subject:digest OR subject:receipt", sort="date") == [
        "Weekly digest",
        "Your receipt",
    ]
    assert await subjects("in:trash") == []
    assert await subjects("is:unread -from:ann", sort="date") == [
        "Weekly digest",
        "Your receipt",
        "Re: Lunch on Friday?",  # the reply in the thread isn't from Ann
    ]

    # Snippets highlight the match.
    r = (await c.get("/api/v1/search", params={"q": "noon"})).json()
    assert "\x02noon\x03" in r["items"][0]["snippet"].lower()

    # Semantic: "invoice" appears nowhere, but means the receipt.
    r = (await c.get("/api/v1/search", params={"q": "invoice"})).json()
    assert r["semantic"] is True
    assert r["items"][0]["subject"] == "Your receipt"

    # Chips and warnings.
    r = (await c.get("/api/v1/search", params={"q": "from:ann -label:nope after:junk"})).json()
    assert [(x["field"], x["value"], x["negated"]) for x in r["chips"]] == [
        ("from", "ann", False),
        ("label", "nope", True),
        ("after", "junk", False),
    ]
    assert len(r["warnings"]) == 2

    # Natural-language search returns an editable query; Ask cites the right message.
    r = await c.post("/api/v1/search/interpret", json={"text": "lunch with Ann"}, headers=_csrf(c))
    assert r.json()["query"] == "from:ann lunch"
    r = await c.post(
        "/api/v1/ask", json={"question": "What did I purchase recently?"}, headers=_csrf(c)
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["found"] and body["sent_to_cloud"]
    assert [s["subject"] for s in body["sources"]] == ["Your receipt"]
    # The visible (HTML) text of the receipt was sent as its excerpt.
    assert "Subject: Your receipt\n\nThanks!" in llm.prompts[-1]
