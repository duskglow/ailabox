"""Web Push end to end: subscribe, new mail arrives, the device gets an encrypted
notification. The push service is a stand-in (no request leaves the test)."""

from __future__ import annotations

import base64
import json
import os
from email.message import EmailMessage
from email.utils import make_msgid
from typing import Any

import http_ece  # type: ignore[import-untyped]
import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from httpx import AsyncClient

from neutron.jmap.client import JmapClient
from tests.test_pgp_integration import _import
from tests.test_stalwart_integration import DOMAIN, PASSWORD, _csrf, stalwart_account

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]

ENDPOINT = "https://push.example.net/send/device-1"


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


async def test_push(
    app_client: AsyncClient,
    stalwart_account: tuple[JmapClient, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import update

    from neutron.config import get_settings
    from neutron.db import engine as db_engine
    from neutron.db.models import Account, Message
    from neutron.push import notify, webpush
    from neutron.sync.engine import AccountSync

    jmap, jmap_account, address = stalwart_account
    c = app_client
    await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert (
        await c.post("/api/v1/mailbox", json={"address": address}, headers=_csrf(c))
    ).status_code == 200
    sessions = db_engine.session_factory()
    async with sessions() as db:
        account = (await db.execute(Account.__table__.select())).first()
        assert account is not None
    sync = AccountSync(jmap, sessions, account.id, jmap_account)
    await sync.sync()

    browser = ec.generate_private_key(ec.SECP256R1())
    auth = os.urandom(16)
    key = (await c.get("/api/v1/push/key")).json()["public_key"]
    assert len(base64.urlsafe_b64decode(key + "==")) == 65  # an uncompressed P-256 point
    r = await c.post(
        "/api/v1/push/subscriptions",
        json={
            "endpoint": ENDPOINT,
            "label": "Test browser",
            "keys": {
                "p256dh": _b64u(
                    browser.public_key().public_bytes(
                        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
                    )
                ),
                "auth": _b64u(auth),
            },
        },
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    assert r.json()["label"] == "Test browser" and r.json()["endpoint_host"] == "push.example.net"
    bad = await c.post(
        "/api/v1/push/subscriptions",
        json={
            "endpoint": "http://push.example.net/x",
            "keys": {"p256dh": "x" * 30, "auth": "y" * 12},
        },
        headers=_csrf(c),
    )
    assert bad.status_code == 422

    received: list[dict[str, Any]] = []

    def push_service(request: httpx.Request) -> httpx.Response:
        assert request.headers["Content-Encoding"] == "aes128gcm"
        assert request.headers["Authorization"].startswith("vapid t=")
        plain = http_ece.decrypt(
            request.content, private_key=browser, auth_secret=auth, version="aes128gcm"
        )
        received.append(json.loads(plain))
        return httpx.Response(201)

    async def no_check(url: str) -> None:
        return None

    monkeypatch.setattr(webpush, "_check_host", no_check)
    client = httpx.AsyncClient(transport=httpx.MockTransport(push_service))

    # New mail arrives; once rules are done, the device hears about it.
    note = EmailMessage()
    note["From"] = f"Pat <pat@{DOMAIN}>"
    note["To"] = address
    note["Subject"] = "Ping from Pat"
    note["Message-ID"] = make_msgid(domain=DOMAIN)
    note.set_content("Invented.")
    await _import(jmap, jmap_account, note.as_bytes())
    await sync.sync()
    async with sessions() as db:
        await db.execute(update(Message).values(rules_pending=False))
        await db.commit()
    settings = get_settings()
    assert await notify.notify_pending(sessions, settings, account.id, client) >= 1
    assert received and received[-1]["title"] == "Pat" and received[-1]["body"] == "Ping from Pat"
    assert received[-1]["thread"] and received[-1]["unread"] >= 1
    # Nothing new: nothing sent.
    count = len(received)
    assert await notify.notify_pending(sessions, settings, account.id, client) == 0
    assert len(received) == count

    # Privacy setting: no sender or subject.
    r = await c.put("/api/v1/push/settings", json={"details": False}, headers=_csrf(c))
    assert r.json() == {"details": False}
    note.replace_header("Message-ID", make_msgid(domain=DOMAIN))
    note.replace_header("Subject", "Second ping")
    await _import(jmap, jmap_account, note.as_bytes())
    await sync.sync()
    async with sessions() as db:
        await db.execute(update(Message).values(rules_pending=False))
        await db.commit()
    await notify.notify_pending(sessions, settings, account.id, client)
    assert received[-1]["title"] == "New mail" and "Second" not in json.dumps(received[-1])

    # A subscription the push service says is gone is dropped.
    def gone(request: httpx.Request) -> httpx.Response:
        return httpx.Response(410)

    async with sessions() as db:
        sent, failed = await notify.deliver(
            db,
            settings,
            account.id,
            {"title": "x", "body": "y"},
            httpx.AsyncClient(transport=httpx.MockTransport(gone)),
        )
    assert (sent, failed) == (0, 1)
    assert (await c.get("/api/v1/push/subscriptions")).json() == []
