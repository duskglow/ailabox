"""Hostile or malformed mail must be handled quickly and safely, and never stop the
processing of other mail. Every input here is invented."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from httpx import AsyncClient

from ailabox import isolate
from ailabox.ai.providers import AIError, OllamaEmbedder, OpenAICompatibleLLM
from ailabox.calendars import events
from ailabox.importer.sources import message_key
from ailabox.mail import html
from ailabox.pgp import core
from ailabox.safe import clean, clean_bytes


def _quick(fn: Any, *args: Any, limit: float = 1.0) -> Any:
    start = time.monotonic()
    out = fn(*args)
    assert time.monotonic() - start < limit, f"{fn.__name__} took too long"
    return out


def test_clean() -> None:
    assert clean("a\x00b\ud800c") == "ab?c"
    assert clean(None) == "" and clean(42) == "42" and len(clean("x" * 5000)) == 2000
    cut = clean_bytes("é" * 400, 501)  # 2 bytes each: cut whole characters only
    assert len(cut.encode()) <= 501 and cut == "é" * 250


def test_css_is_cleaned_in_linear_time() -> None:
    assert (
        html._clean_css("background: url('https://t.example/x.gif') red") == "background: none red"
    )
    kept = "background: url(data:image/png;base64,AAAA)"
    assert html._clean_css(kept) == kept
    assert html._clean_css("x: url(https://t.example/a") == "x: none"  # unterminated
    assert html._clean_css("width: expression(alert(1))") == "width: alert(1))"
    _quick(html._clean_css, "url(" * 200_000)
    _quick(html._clean_css, "url( " * 50_000 + ")")
    hostile = "<p>hi</p>" + "<style>" * 100_000 + "a{b:url(x)}"
    _quick(html._clean_style_blocks, hostile)
    cleaned = html._clean_style_blocks("<style>a{background:url(http://x)}</style><p>t</p>")
    assert cleaned == "<style>a{background:none}</style><p>t</p>"


def test_cleartext_fallback_is_linear() -> None:
    signed = (
        b"-----BEGIN PGP SIGNED MESSAGE-----\r\nHash: SHA256\r\n\r\n"
        b"Hello\r\n- -- dashes\r\n-----BEGIN PGP SIGNATURE-----\r\nxx\r\n"
    )
    assert core._strip_cleartext(signed) == b"Hello\n-- dashes"
    hostile = b"-----BEGIN PGP SIGNED MESSAGE-----\n" + b"aaaa\n" * 50_000
    _quick(core._strip_cleartext, hostile)


def test_recurrence_is_bounded() -> None:
    now = datetime.now(UTC)
    start, end = now, now + timedelta(days=7)

    def expanded(rule: dict[str, Any]) -> list[Any]:
        event = {
            "start": "1970-01-01T00:00:00",
            "timeZone": "UTC",
            "duration": "PT1H",
            "title": "Invented",
            "recurrenceRules": [rule],
        }
        return _quick(events.occurrences, event, start, end, ZoneInfo("UTC"), limit=5.0)

    assert expanded({"frequency": "secondly"}) == []  # not expanded: shows once, in 1970
    assert expanded({"frequency": "minutely"}) == []
    hourly = expanded({"frequency": "hourly"})  # the step cap is reached before today
    assert len(hourly) <= events.MAX_OCCURRENCES
    assert expanded({"frequency": "daily", "count": "many"}) == []  # malformed: ignored
    assert len(expanded({"frequency": "daily"})) >= 7


def test_message_keys_fit() -> None:
    assert message_key("<a@b>") == "mid:a@b"
    long = message_key("<" + "x" * 1000 + "@example.com>")
    assert long.startswith("mih:") and len(long) <= 300
    assert message_key("<a\x00b@c>") == "mid:ab@c"


async def test_provider_failures_become_ai_errors() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def garbage(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": True})

    embedder = OllamaEmbedder("http://ollama.invalid", "m", transport=httpx.MockTransport(timeout))
    with pytest.raises(AIError, match="too long"):
        await embedder.embed(["text"], "document")
    llm = OpenAICompatibleLLM("http://llm.invalid", "m", transport=httpx.MockTransport(garbage))
    with pytest.raises(AIError, match="couldn't be read"):
        await llm.complete_json("system", "prompt", {"type": "object"})
    short = OllamaEmbedder(
        "http://ollama.invalid",
        "m",
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"embeddings": []})),
    )
    with pytest.raises(AIError, match="wrong number"):
        await short.embed(["a", "b"], "document")


def _hog() -> int:
    data = bytearray(4 * 1024 * 1024 * 1024)  # more than the worker may have
    return len(data)


def _double(n: int) -> int:
    return n * 2


async def test_isolated_work_survives_running_out_of_memory() -> None:
    assert await isolate.run(_double, 21) == 42
    with pytest.raises(isolate.IsolatedError):
        await isolate.run(_hog)
    assert await isolate.run(_double, 2) == 4  # a fresh worker takes over


@pytest.mark.db
async def test_learned_keys_bind_only_their_sender(app_client: AsyncClient) -> None:
    from sqlalchemy import select

    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account
    from ailabox.pgp.store import load_keyring, save_key
    from tests.test_stalwart_integration import PASSWORD

    await app_client.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    sessions = db_engine.session_factory()
    key = core.generate("Mallory", "boss@corp.example")  # claims someone else's address
    async with sessions() as db:
        account = await db.scalar(select(Account))
        assert account is not None
        row = await save_key(
            db,
            account.id,
            core.public_part(key),
            source="autocrypt",
            bind_to="mallory@evil.example",
        )
        await db.commit()
        assert row.emails == ["mallory@evil.example"]
        ring = await load_keyring(db, account.id)
    info = core.key_info(ring.certs[0])
    assert "boss@corp.example" in info.emails  # what the key claims...
    assert ring.emails_for(info) == ["mallory@evil.example"]  # ...isn't what it's trusted for
    assert ring.spec.public and ring.spec.public[0][1] == ["mallory@evil.example"]
