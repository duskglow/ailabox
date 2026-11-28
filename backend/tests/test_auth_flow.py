"""End-to-end auth flow against a real database."""

from __future__ import annotations

import pyotp
import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.db

PASSWORD = "a long test password"


async def _setup_admin(client: AsyncClient) -> None:
    r = await client.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text


def _csrf(client: AsyncClient) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("ailabox_csrf", "")}


async def test_setup_then_login(app_client: AsyncClient) -> None:
    c = app_client
    assert (await c.get("/api/v1/health")).json()["database"] == "ok"
    assert (await c.get("/api/v1/setup")).json()["needs_setup"] is True

    bad = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "wrong", "username": "admin", "password": PASSWORD},
    )
    assert bad.status_code == 403

    await _setup_admin(c)
    assert (await c.get("/api/v1/setup")).json()["needs_setup"] is False
    assert (await c.get("/api/v1/auth/me")).json()["username"] == "admin"

    again = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "x", "password": PASSWORD},
    )
    assert again.status_code == 409

    # Unsafe requests need the CSRF header.
    assert (await c.post("/api/v1/auth/logout")).status_code == 403
    assert (await c.post("/api/v1/auth/logout", headers=_csrf(c))).status_code == 204
    c.cookies.clear()
    assert (await c.get("/api/v1/auth/me")).status_code == 401

    wrong = await c.post("/api/v1/auth/login", json={"username": "admin", "password": "nope"})
    assert wrong.status_code == 401
    ok = await c.post("/api/v1/auth/login", json={"username": "ADMIN", "password": PASSWORD})
    assert ok.status_code == 200


async def test_totp_and_tokens(app_client: AsyncClient) -> None:
    c = app_client
    await _setup_admin(c)

    setup = (await c.post("/api/v1/auth/totp/setup", headers=_csrf(c))).json()
    totp = pyotp.TOTP(setup["secret"])
    r = await c.post("/api/v1/auth/totp/enable", json={"code": totp.now()}, headers=_csrf(c))
    assert r.json()["totp_enabled"] is True

    c.cookies.clear()
    r = await c.post("/api/v1/auth/login", json={"username": "admin", "password": PASSWORD})
    assert r.status_code == 401 and r.json()["detail"] == "totp_required"
    # The code just used to enable two-factor can't be replayed; use the next window.
    import time

    code = totp.at(time.time() + 30)
    r = await c.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": PASSWORD, "totp_code": code},
    )
    assert r.status_code == 200, r.text

    created = await c.post(
        "/api/v1/tokens", json={"name": "script", "scopes": ["mail:read"]}, headers=_csrf(c)
    )
    assert created.status_code == 201
    token = created.json()["token"]

    bearer = AsyncClient(transport=c._transport, base_url="http://testserver")
    me = await bearer.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    # Tokens can't manage tokens.
    listing = await bearer.get("/api/v1/tokens", headers={"Authorization": f"Bearer {token}"})
    assert listing.status_code == 403
    await bearer.aclose()

    token_id = created.json()["id"]
    assert (await c.delete(f"/api/v1/tokens/{token_id}", headers=_csrf(c))).status_code == 204
