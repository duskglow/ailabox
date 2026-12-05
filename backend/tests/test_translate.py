"""Language detection and translation, with invented text and fake engines."""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from ailabox.config import TranslationSettings
from ailabox.translate import builtin
from ailabox.translate.base import TranslateError, join, pieces
from ailabox.translate.detect import detect
from ailabox.translate.remote import RemoteTranslator
from tests.test_stalwart_integration import PASSWORD, _csrf


def test_detect() -> None:
    turkish = "Merhaba, toplantı yarın saat onda olacak. Lütfen faturanızı ödeyin."  # noqa: RUF001
    assert detect(turkish) == "tr"
    assert detect("The meeting is tomorrow at ten. Please pay the invoice by Friday.") == "en"
    assert detect("会議は明日の十時です。請求書を金曜日までにお支払いください。") == "ja"
    assert detect("ok") is None  # too short to tell
    assert detect("https://example.com/a/b/c?d=e") is None


def test_pieces_keep_lines() -> None:
    text = "Hello there. How are you?\n\n\n\nSecond line!\n" + "word " * 300
    lines = pieces(text)
    assert lines[0] == ["Hello there.", "How are you?"]
    assert lines[1] == []  # blank lines collapse to one
    assert lines[2] == ["Second line!"]
    assert all(len(s) <= 600 for s in lines[3])
    assert join([["A.", "B."], [], ["C."]]) == "A. B.\n\nC."


def test_index_and_routes() -> None:
    data = [
        {"from_code": "tr", "to_code": "en", "from_name": "Turkish", "to_name": "English",
         "package_version": "1.5", "links": ["https://packs.example/tr_en.zip", "ipfs://x"]},
        {"from_code": "en", "to_code": "de", "from_name": "English", "to_name": "German",
         "links": ["https://packs.example/en_de.zip"]},
        {"from_code": "../x", "to_code": "en", "links": ["https://bad.example/"]},
        {"from_code": "fr", "to_code": "en", "links": ["http://insecure.example/"]},
    ]  # fmt: skip
    packs = builtin.parse_index(data)
    assert [p.key for p in packs] == ["tr_en", "en_de"]
    assert packs[0].links == ("https://packs.example/tr_en.zip",)
    assert [p.key for p in builtin.needed(packs, "tr", "de")] == ["tr_en", "en_de"]
    assert builtin.needed(packs, "fr", "en") == []
    assert builtin.route({"tr_en", "en_de"}, "tr", "de") == ["tr_en", "en_de"]
    assert builtin.route({"tr_en"}, "tr", "en") == ["tr_en"]
    assert builtin.route({"tr_en"}, "tr", "de") is None


def _pack(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)
    return path


def test_safe_extract(tmp_path: Path) -> None:
    meta = json.dumps({"from_code": "tr", "to_code": "en"}).encode()
    good = _pack(tmp_path / "good.zip", {"translate-tr_en/metadata.json": meta,
                                         "translate-tr_en/model/model.bin": b"x"})  # fmt: skip
    folder = builtin._safe_extract(good, tmp_path / "out")
    assert folder.name == "translate-tr_en"
    evil = _pack(tmp_path / "evil.zip", {"../../escape.txt": b"x", "a/metadata.json": meta})
    with pytest.raises(TranslateError):
        builtin._safe_extract(evil, tmp_path / "out2")
    assert not (tmp_path / "escape.txt").exists()


async def test_install_checks_the_pack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = TranslationSettings(models_dir=str(tmp_path))
    pack = builtin.Pack("tr", "en", "Turkish", "English", "1", ("https://packs.example/p",))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:  # metadata says German, not Turkish
        z.writestr("p/metadata.json", json.dumps({"from_code": "de", "to_code": "en"}))
        z.writestr("p/model/model.bin", b"x")
        z.writestr("p/sentencepiece.model", b"x")

    async def fake_download(url: str, dest: Path, key: str) -> None:
        dest.write_bytes(buf.getvalue())  # noqa: ASYNC240 - a test double

    monkeypatch.setattr(builtin, "_download", fake_download)
    with pytest.raises(TranslateError):
        await builtin.install(settings, pack)
    assert builtin.installed(settings) == {}
    assert builtin.progress["tr_en"][2]  # the error is shown
    builtin.progress.clear()


async def test_remote_client() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/translate":
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"translatedText": "Good morning"})
        if request.url.path == "/languages":
            return httpx.Response(200, json=[{"code": "en"}, {"code": "de"}])
        return httpx.Response(404)

    remote = RemoteTranslator("http://lt.example/", "k", transport=httpx.MockTransport(handler))
    assert await remote.translate("Guten Morgen", "de", "en") == "Good morning"
    assert seen[0] == {"q": "Guten Morgen", "source": "de", "target": "en", "format": "text",
                       "api_key": "k"}  # fmt: skip
    assert await remote.languages() == {"en", "de"}

    down = RemoteTranslator(
        "http://lt.example", transport=httpx.MockTransport(lambda r: httpx.Response(503))
    )
    with pytest.raises(TranslateError) as e:
        await down.translate("x", "de", "en")
    assert e.value.retryable


def test_hard_languages_go_to_the_language_model() -> None:
    from ailabox.config import AISettings, Settings
    from ailabox.translate import service

    config = service.TranslationConfig(mode="remote", remote_url="http://lt.example")
    with_llm = Settings(ai=AISettings(llm_provider="openai_compatible",  # type: ignore[call-arg]
                                      openai_compatible_url="http://llm.example",
                                      llm_classification=True))  # fmt: skip
    assert service.mode_for(config, with_llm, "ja") == "llm"
    assert service.mode_for(config, with_llm, "de") == "remote"
    # No language model allowed to read mail: the main engine does them all.
    assert service.mode_for(config, Settings(), "ja") == "remote"
    offer = service.offer(config, with_llm, "ja")
    assert offer is not None and offer.engine == "llm" and offer.status == "ready"


@pytest.mark.db
async def test_offer_translate_and_cache(app_client: AsyncClient, monkeypatch: Any) -> None:
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, Message, MessageText
    from ailabox.translate import service

    c = app_client
    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201
    sessions = db_engine.session_factory()
    async with sessions() as db:
        account = await db.scalar(select(Account))
        assert account is not None
        account.jmap_account_id = "acct"
        ids = {}
        for key, lang in [("tr", "tr"), ("en", "en"), ("none", None)]:
            m = Message(
                id=uuid.uuid4(), account_id=account.id, jmap_id=key, thread_jmap_id=key,
                blob_id=key, mailbox_ids=[], keywords=[], subject=key,
                from_=[{"name": "", "email": "a@example.com"}], to=[], cc=[], bcc=[],
                reply_to=[], received_at=datetime.now(UTC), lang=lang, lang_pending=False,
            )  # fmt: skip
            db.add(m)
            await db.flush()
            db.add(MessageText(message_id=m.id, text=f"Invented text ({key})."))
            ids[key] = m.id
        await db.commit()

    calls: list[tuple[str, str, str]] = []

    class Fake:
        engine = "fake"

        async def translate(self, text: str, source: str, target: str) -> str:
            calls.append((text, source, target))
            return f"[{target}] {text}"

    monkeypatch.setattr(service, "translator", lambda *a: Fake())
    # Built in, nothing installed: offered, but not ready.
    from ailabox.config import Settings

    s = Settings()
    config = service.TranslationConfig()  # type: ignore[call-arg]
    offer = service.offer(config, s, "tr")
    assert offer is not None and offer.status == "not_installed"
    assert service.offer(config, s, "en") is None  # a language I read
    assert service.offer(config, s, None) is None
    assert service.offer(service.TranslationConfig(mode="off"), s, "tr") is None  # type: ignore[call-arg]

    r = await c.post(f"/api/v1/messages/{ids['tr']}/translate", headers=_csrf(c))
    assert r.status_code == 409  # pack not installed
    # Remote mode: ready.
    r = await c.put(
        "/api/v1/admin/translation",
        json={"mode": "remote", "remote_url": "http://lt.example", "target": "en"},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    # The languages you read are your own choice now (Settings → AI).
    r = await c.patch(
        "/api/v1/me/settings",
        json={"choices": {"translate.read_languages": ["en", "DE "]}},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    read = next(x for x in r.json()["settings"] if x["key"] == "translate.read_languages")
    assert read["value"] == ["en", "de"] and read["chosen"]
    for _ in range(2):
        r = await c.post(f"/api/v1/messages/{ids['tr']}/translate", headers=_csrf(c))
        assert r.status_code == 200, r.text
        assert r.json()["text"] == "[en] Invented text (tr)."
        assert r.json()["source_name"] == "Turkish"
    assert len(calls) == 1  # kept after the first time
    r = await c.post(f"/api/v1/messages/{ids['en']}/translate", headers=_csrf(c))
    assert r.status_code == 409
