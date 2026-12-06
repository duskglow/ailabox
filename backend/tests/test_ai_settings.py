"""Administration → AI: saving, checking and going back to the configuration file's settings,
with keys stored encrypted and changes picked up without a restart."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tests.test_stalwart_integration import PASSWORD, _csrf

pytestmark = [pytest.mark.db]

LOCAL = {
    "embedding_provider": "openai_compatible",
    "embedding_model": "nomic-embed-text-v1.5",
    "embedding_url": "http://gpu.example:8081/",
    "embedding_api_key": "invented-embedding-key",
    "llm_provider": "openai_compatible",
    "llm_model": "qwen3-14b",
    "llm_url": "http://gpu.example:8080",
    "api_key": "invented-llm-key",
    "ollama_url": "",
    "llm_temperature": 0.2,
    "llm_disable_thinking": True,
}


async def test_ai_settings(app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from ailabox.ai import runtime
    from ailabox.ai.checks import CheckResult
    from ailabox.api.v1 import ai as ai_api
    from ailabox.config import get_settings
    from ailabox.db import engine as db_engine
    from ailabox.db.models import InstanceSetting

    c = app_client
    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    settings = c._transport.app.dependency_overrides[get_settings]()  # type: ignore[attr-defined]

    start = (await c.get("/api/v1/admin/ai")).json()
    assert start["source"] == "file" and start["llm_provider"] == "none"
    assert start["has_api_key"] is False

    bad = await c.put(
        "/api/v1/admin/ai", json={**LOCAL, "llm_url": "gpu.example:8080"}, headers=_csrf(c)
    )
    assert bad.status_code == 422 and "http://" in bad.json()["detail"]
    claude = await c.put(
        "/api/v1/admin/ai",
        json={**LOCAL, "llm_provider": "anthropic", "api_key": ""},
        headers=_csrf(c),
    )
    assert claude.status_code == 422 and "Anthropic" in claude.json()["detail"]

    # Checking tries the settings without saving them.
    seen: list[Any] = []

    async def fake_emb(ai: Any) -> CheckResult:
        seen.append(ai)
        return CheckResult(True, True, "Model fake, 768 dimensions.", 0.1)

    async def fake_llm(ai: Any, long: bool = False) -> list[CheckResult]:
        return [CheckResult(True, False, "Short prompt: it answered wrongly.", 0.5)]

    monkeypatch.setattr(ai_api, "check_embeddings", fake_emb)
    monkeypatch.setattr(ai_api, "check_llm", fake_llm)
    r = await c.post("/api/v1/admin/ai/check", json=LOCAL, headers=_csrf(c))
    assert r.status_code == 200, r.text
    assert r.json()["embeddings"]["ok"] and not r.json()["llm"][0]["ok"]
    assert seen[0].embedding_url == "http://gpu.example:8081"
    assert seen[0].embedding_api_key.get_secret_value() == "invented-embedding-key"
    assert (await c.get("/api/v1/admin/ai")).json()["source"] == "file"

    # Each model can be checked on its own.
    r = await c.post("/api/v1/admin/ai/check?only=llm", json=LOCAL, headers=_csrf(c))
    assert r.json()["embeddings"] is None and len(r.json()["llm"]) == 1 and len(seen) == 1
    r = await c.post("/api/v1/admin/ai/check?only=embeddings", json=LOCAL, headers=_csrf(c))
    assert r.json()["embeddings"]["ok"] and r.json()["llm"] == [] and len(seen) == 2
    r = await c.post("/api/v1/admin/ai/check?only=other", json=LOCAL, headers=_csrf(c))
    assert r.status_code == 422

    # Saving applies at once, and stores the keys encrypted.
    r = await c.put("/api/v1/admin/ai", json=LOCAL, headers=_csrf(c))
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["source"] == "app" and out["llm_provider"] == "openai_compatible"
    assert out["has_api_key"] and out["has_embedding_api_key"]
    assert "api_key" not in out and "invented" not in r.text
    assert settings.ai.api_key.get_secret_value() == "invented-llm-key"
    async with db_engine.session_factory()() as db:
        row = await db.scalar(select(InstanceSetting).where(InstanceSetting.key == runtime.KEY))
        assert row is not None
        assert "invented" not in str(row.value) and str(row.value["api_key"]).startswith("v1:")

    # Saving without a key keeps the stored one; an empty key removes it.
    r = await c.put(
        "/api/v1/admin/ai",
        json={**LOCAL, "api_key": None, "embedding_api_key": None, "llm_model": "other"},
        headers=_csrf(c),
    )
    assert r.json()["llm_model"] == "other" and r.json()["has_api_key"]
    assert settings.ai.api_key.get_secret_value() == "invented-llm-key"
    r = await c.put(
        "/api/v1/admin/ai",
        json={**LOCAL, "api_key": "", "embedding_api_key": ""},
        headers=_csrf(c),
    )
    assert r.json()["has_api_key"] is False

    # Another process notices the change: a fresh copy of the file's settings, brought
    # up to date from the database.
    from ailabox.config import Settings

    other = Settings(database=settings.database)  # type: ignore[call-arg]
    assert other.ai.llm_provider == "none"
    assert await runtime.apply(other, db_engine.session_factory())
    assert other.ai.llm_provider == "openai_compatible" and other.ai.llm_model == "qwen3-14b"
    assert not await runtime.apply(other, db_engine.session_factory())  # nothing new

    # Going back to the configuration file's settings.
    r = await c.delete("/api/v1/admin/ai", headers=_csrf(c))
    assert r.json()["source"] == "file" and r.json()["llm_provider"] == "none"
    assert settings.ai.llm_provider == "none"
