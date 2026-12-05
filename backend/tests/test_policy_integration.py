"""Policies through the API: an administrator decides, a person who isn't one lives with it.

Everyone and everything here is invented.
"""

from __future__ import annotations

import time

import pyotp
import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.db

PASSWORD = "a long test password"


def _csrf(c: AsyncClient) -> dict[str, str]:
    return {"X-CSRF-Token": c.cookies.get("ailabox_csrf", "")}


async def _login(c: AsyncClient, username: str, code: str | None = None) -> None:
    c.cookies.clear()
    body = {"username": username, "password": PASSWORD}
    if code:
        body["totp_code"] = code
    r = await c.post("/api/v1/auth/login", json=body)
    assert r.status_code == 200, r.text


async def _admin_and_person(c: AsyncClient) -> None:
    from ailabox.auth.crypto import hash_password
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, User

    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    async with db_engine.session_factory()() as db:
        account = Account(name="Robin", preferences={})
        db.add(account)
        await db.flush()
        db.add(
            User(
                account_id=account.id,
                username="robin",
                password_hash=hash_password(PASSWORD),
                is_admin=False,
            )
        )
        await db.commit()


async def _set(c: AsyncClient, key: str, policy: object) -> None:
    r = await c.put(f"/api/v1/admin/policies/{key}", json={"policy": policy}, headers=_csrf(c))
    assert r.status_code == 200, r.text


def _setting(body: dict[str, object], key: str) -> dict[str, object]:
    return next(s for s in body["settings"] if s["key"] == key)  # type: ignore[attr-defined, index]


async def test_preferences_locked_or_left_to_each_person(app_client: AsyncClient) -> None:
    c = app_client
    await _admin_and_person(c)
    listed = (await c.get("/api/v1/admin/policies")).json()
    assert {p["key"] for p in listed} >= {"ai.read_mail", "import.own_mail", "aliases.create"}
    assert all(p["policy"] is None for p in listed)
    r = await c.put(
        "/api/v1/admin/policies/ai.read_mail", json={"policy": {"mode": "set"}}, headers=_csrf(c)
    )
    assert r.status_code == 422
    await _set(c, "ai.read_mail", {"mode": "set", "value": False})
    await _set(c, "ai.today_briefing", {"mode": "user", "default": False})

    await _login(c, "robin")
    assert (await c.get("/api/v1/admin/policies")).status_code == 403
    mine = (await c.get("/api/v1/me/settings")).json()
    read = _setting(mine, "ai.read_mail")
    assert (read["value"], read["locked"]) == (False, True)
    brief = _setting(mine, "ai.today_briefing")
    assert (brief["value"], brief["locked"], brief["chosen"]) == (False, False, False)
    assert mine["can"] == {"import_mail": True, "api_tokens": True, "alias_domains": "all"}

    r = await c.patch(
        "/api/v1/me/settings", json={"choices": {"ai.read_mail": True}}, headers=_csrf(c)
    )
    assert r.status_code == 409 and "administrator" in r.json()["detail"]
    r = await c.patch(
        "/api/v1/me/settings", json={"choices": {"ai.today_briefing": True}}, headers=_csrf(c)
    )
    assert r.status_code == 200, r.text
    brief = _setting(r.json(), "ai.today_briefing")
    assert (brief["value"], brief["chosen"]) == (True, True)
    # Back to the default.
    r = await c.patch(
        "/api/v1/me/settings", json={"choices": {"ai.today_briefing": None}}, headers=_csrf(c)
    )
    assert _setting(r.json(), "ai.today_briefing")["value"] is False
    r = await c.patch(
        "/api/v1/me/settings", json={"choices": {"import.own_mail": True}}, headers=_csrf(c)
    )
    assert r.status_code == 422  # a permission isn't a person's choice


async def test_permissions(app_client: AsyncClient) -> None:
    c = app_client
    await _admin_and_person(c)
    imap = {"host": "imap.example.com", "port": 993, "username": "robin", "password": "x"}

    # By default, people may import, but not from the server's own network.
    await _login(c, "robin")
    local = {**imap, "host": "127.0.0.1"}
    r = await c.post("/api/v1/imports/check", json=local, headers=_csrf(c))
    assert r.status_code == 403 and "private network" in r.json()["detail"]
    r = await c.post("/api/v1/tokens", json={"name": "script"}, headers=_csrf(c))
    assert r.status_code == 201, r.text
    token = r.json()["token"]
    assert (await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})).is_success

    # The administrator turns importing and tokens off.
    await _login(c, "admin")
    await _set(c, "import.own_mail", {"allowed": False})
    await _set(c, "security.api_tokens", {"allowed": False})
    await _set(c, "aliases.create", {"domains": ["mail.example.com"]})

    await _login(c, "robin")
    r = await c.post("/api/v1/imports/check", json=imap, headers=_csrf(c))
    assert r.status_code == 403 and "importing" in r.json()["detail"]
    assert (await c.get("/api/v1/imports")).status_code == 403
    r = await c.post("/api/v1/tokens", json={"name": "another"}, headers=_csrf(c))
    assert r.status_code == 403
    c.cookies.clear()
    r = await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403  # existing tokens stop working
    await _login(c, "robin")
    can = (await c.get("/api/v1/me/settings")).json()["can"]
    assert can == {"import_mail": False, "api_tokens": False, "alias_domains": ["mail.example.com"]}

    # Administrators aren't restricted.
    await _login(c, "admin")
    assert (await c.get("/api/v1/imports")).status_code == 200
    can = (await c.get("/api/v1/me/settings")).json()["can"]
    assert can == {"import_mail": True, "api_tokens": True, "alias_domains": "all"}


async def test_required_two_step_sign_in(app_client: AsyncClient) -> None:
    c = app_client
    await _admin_and_person(c)
    await _set(c, "security.require_2fa", {"allowed": True})

    await _login(c, "robin")
    me = (await c.get("/api/v1/auth/me")).json()
    assert me["must_set_up_2fa"] is True
    r = await c.get("/api/v1/me/settings")
    assert r.status_code == 403 and r.json()["detail"] == "two_factor_required"

    setup = (await c.post("/api/v1/auth/totp/setup", headers=_csrf(c))).json()
    totp = pyotp.TOTP(setup["secret"])
    r = await c.post("/api/v1/auth/totp/enable", json={"code": totp.now()}, headers=_csrf(c))
    assert r.status_code == 200 and r.json()["must_set_up_2fa"] is False
    assert (await c.get("/api/v1/me/settings")).status_code == 200
    # It can't be turned off while it's required.
    r = await c.post(
        "/api/v1/auth/totp/disable",
        json={"code": totp.at(time.time() + 30), "password": PASSWORD},
        headers=_csrf(c),
    )
    assert r.status_code == 409
