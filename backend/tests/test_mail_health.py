"""Mail flow health (ailabox/mail/health.py): mail arriving, sync keeping up, AI answering."""

from __future__ import annotations

import socket
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

from ailabox.config import Settings
from ailabox.jmap.client import JmapClient
from ailabox.mail import health
from tests.test_stalwart_integration import PASSWORD, _csrf, stalwart_account

__all__ = ["stalwart_account"]

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


def _health(received: datetime | None, synced: datetime | None) -> health.Health:
    h = health.Health(checked_at=NOW)
    h.accounts = [health.AccountMail(uuid.uuid4(), "Ann", received, synced)]
    return h


def _codes(h: health.Health) -> list[str]:
    return [code for code, _ in health.problems(h)]


def test_quiet_mail_server() -> None:
    assert _codes(_health(NOW - timedelta(hours=2), NOW - timedelta(hours=2))) == []
    quiet = _health(NOW - timedelta(hours=20), NOW - timedelta(hours=20))
    assert _codes(quiet) == ["no_mail"]
    assert "20 hours" in health.problems(quiet)[0][1]
    quiet.quiet_hours = 0
    assert _codes(quiet) == []
    quiet.quiet_hours = 24
    assert _codes(quiet) == []
    assert _codes(_health(None, None)) == []  # a new server with no mail yet


def test_sync_behind() -> None:
    # Stalwart has mail from an hour ago that Ailabox doesn't.
    assert _codes(_health(NOW - timedelta(hours=1), NOW - timedelta(hours=3))) == ["sync_behind"]
    assert _codes(_health(NOW - timedelta(hours=1), None)) == ["sync_behind"]
    # Just arrived: sync gets a few minutes.
    assert _codes(_health(NOW - timedelta(minutes=2), NOW - timedelta(hours=3))) == []


def test_unreachable_model() -> None:
    h = _health(NOW, NOW)
    h.services = [
        health.Service("embedding", "openai_compatible", "nomic", "10.0.0.36:9931", False,
                       "Can't connect to 10.0.0.36:9931 (ConnectError)."),
        health.Service("language", "anthropic", "", "api.anthropic.com", None, "cloud"),
    ]  # fmt: skip
    h.queues = [health.Queue("embedding", "Search index (meaning)", 37, NOW)]
    [(code, message)] = health.problems(h)
    assert code == "ai_unreachable"
    assert "37 waiting" in message and "search by meaning" in message

    # One server running both models: one warning naming both.
    h.services[1] = health.Service(
        "language", "openai_compatible", "qwen", "10.0.0.36:9931", False, "Can't connect."
    )
    h.queues.append(health.Queue("classify", "Classification", 5, NOW))
    [(_, message)] = health.problems(h)
    assert "embedding model (nomic) and the language model (qwen)" in message
    assert "42 waiting" in message


def test_host_hides_credentials() -> None:
    assert health._host("http://user:secret@models.example:9931/v1") == "models.example:9931"
    assert health._host("https://models.example") == "models.example"


async def test_probe() -> None:
    with socket.socket() as s:  # a port nothing listens on
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    ok, message = await health._probe(f"http://127.0.0.1:{port}")
    assert not ok and "Can't connect" in message


async def test_services_follow_settings() -> None:
    settings = Settings()
    assert await health._services(settings) == []  # no AI configured
    settings.ai.llm_provider = "anthropic"
    [s] = await health._services(settings)
    assert s.reachable is None


@pytest.mark.db
@pytest.mark.stalwart
async def test_health_api(
    app_client: AsyncClient,
    stalwart_account: tuple[JmapClient, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import delete, select

    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, Message
    from ailabox.sync.engine import AccountSync

    jmap, jmap_account, address = stalwart_account
    c = app_client
    assert (await c.get("/api/v1/admin/mailserver/health")).status_code == 401
    await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    await c.post("/api/v1/mailbox", json={"address": address}, headers=_csrf(c))
    sessions = db_engine.session_factory()
    async with sessions() as db:
        account_id = await db.scalar(select(Account.id))
    assert account_id is not None
    await AccountSync(jmap, sessions, account_id, jmap_account).sync()

    r = await c.get("/api/v1/admin/mailserver/health", params={"fresh": True})
    assert r.status_code == 200, r.text
    out = r.json()
    [acct] = out["accounts"]
    assert acct["newest_received"] and acct["newest_received"] == acct["newest_synced"]
    assert acct["error"] is None
    queues = {q["key"]: q["waiting"] for q in out["queues"]}
    assert queues["text"] == 4  # nothing indexed yet
    assert "embedding" not in queues  # no embedding model configured
    assert out["services"] == []

    status = (await c.get("/api/v1/admin/mailserver/status", params={"fresh": True})).json()
    assert not {p["code"] for p in status["problems"]} & {"no_mail", "sync_behind"}

    # How long is too quiet: the configuration file's value until it's set in the app.
    assert out["quiet_hours"] == 12 and out["quiet_hours_saved"] is False
    url = "/api/v1/admin/mailserver/quiet-hours"
    assert (await c.put(url, json={"hours": 3})).status_code == 403  # no CSRF token
    assert (await c.put(url, json={"hours": -1}, headers=_csrf(c))).status_code == 422
    r = await c.put(url, json={"hours": 3}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    assert (r.json()["quiet_hours"], r.json()["quiet_hours_saved"]) == (3, True)
    r = await c.put(url, json={"hours": 0}, headers=_csrf(c))
    assert (r.json()["quiet_hours"], r.json()["quiet_hours_saved"]) == (0, True)
    r = await c.put(url, json={"hours": None}, headers=_csrf(c))
    assert (r.json()["quiet_hours"], r.json()["quiet_hours_saved"]) == (12, False)

    # Ailabox loses the newest message: it's behind Stalwart.
    async with sessions() as db:
        newest = await db.scalar(select(Message.id).order_by(Message.received_at.desc()).limit(1))
        await db.execute(delete(Message).where(Message.id == newest))
        await db.commit()
    monkeypatch.setattr(health, "SYNC_GRACE", timedelta(0))
    status = (await c.get("/api/v1/admin/mailserver/status", params={"fresh": True})).json()
    assert "sync_behind" in {p["code"] for p in status["problems"]}
