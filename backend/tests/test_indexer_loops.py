"""The indexer's two loops: text indexing doesn't wait for a slow embedding model."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest

from ailabox.config import Settings
from ailabox.search import indexer as indexer_module
from ailabox.search.indexer import Indexer


async def test_text_keeps_going_while_embedding_is_slow(monkeypatch: pytest.MonkeyPatch) -> None:
    ix = Indexer.__new__(Indexer)
    ix.settings = Settings()
    ix.settings.search.index_pause_seconds = 0
    texts: list[int] = []
    release = asyncio.Event()

    async def index_text(account_id: uuid.UUID, jmap_account: str) -> int:
        texts.append(1)
        return 1 if len(texts) < 50 else 0

    async def embed(account_id: uuid.UUID) -> int:
        await release.wait()  # a model that takes its time
        return 0

    async def nothing(*args: Any, **kwargs: Any) -> int:
        return 0

    ix.index_text = index_text  # type: ignore[method-assign]
    ix.embed = embed  # type: ignore[method-assign]
    ix.detect_languages = nothing  # type: ignore[method-assign]
    ix.sessionmaker = None  # type: ignore[assignment]
    ix.jmap = None  # type: ignore[assignment]
    ix.embedder = None
    ix.llm = None
    for name in ("run_pending", "notify_pending", "classify_pending", "score_pending"):
        monkeypatch.setattr(indexer_module, name, nothing)
    monkeypatch.setattr(indexer_module.brief, "refresh", nothing)
    monkeypatch.setattr(indexer_module.learned, "maybe_train", nothing)
    monkeypatch.setattr(indexer_module.backlog, "run_step", nothing)
    monkeypatch.setattr(indexer_module.senders, "categorize_pending", nothing)

    task = asyncio.create_task(ix.run_account(uuid.uuid4(), "acct", asyncio.Event()))
    for _ in range(200):
        if len(texts) >= 50:
            break
        await asyncio.sleep(0.01)
    assert len(texts) >= 50  # all the text work happened while embedding was stuck
    release.set()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
