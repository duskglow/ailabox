"""Administration → People, end to end, against the test Stalwart. Everyone is invented."""

from __future__ import annotations

import secrets

import pytest
from httpx import AsyncClient

from ailabox import stalwart
from ailabox.jmap.client import JmapClient
from tests.test_stalwart_integration import DOMAIN, PASSWORD, _csrf, stalwart_account

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]

NEW_PASSWORD = "robin's own long password"


async def _login(c: AsyncClient, username: str, password: str) -> None:
    c.cookies.clear()
    r = await c.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text


async def test_people(
    app_client: AsyncClient, stalwart_account: tuple[JmapClient, str, str]
) -> None:
    jmap, _, admin_address = stalwart_account
    c = app_client
    await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert (
        await c.post("/api/v1/mailbox", json={"address": admin_address}, headers=_csrf(c))
    ).is_success

    local = "robin-" + secrets.token_hex(3)
    address = f"{local}@{DOMAIN}"
    temporary = secrets.token_urlsafe(12)
    try:
        # Add Robin with a new mailbox.
        r = await c.post(
            "/api/v1/admin/users",
            json={
                "name": "Robin Example", "username": local, "password": temporary,
                "mailbox": {"kind": "new", "address": address,
                            "mail_password": secrets.token_urlsafe(12)},
            },
            headers=_csrf(c),
        )  # fmt: skip
        assert r.status_code == 201, r.text
        robin = r.json()
        assert robin["email_address"] == address and robin["must_change_password"]
        r = await c.post(
            "/api/v1/admin/users",
            json={"name": "Again", "username": local.upper(), "password": temporary},
            headers=_csrf(c),
        )
        assert r.status_code == 409  # sign-in names are unique, ignoring case
        me = (await c.get("/api/v1/auth/me")).json()

        # The last administrator stays one.
        r = await c.patch(
            f"/api/v1/admin/users/{me['id']}", json={"is_admin": False}, headers=_csrf(c)
        )
        assert r.status_code == 409
        r = await c.post(f"/api/v1/admin/users/{me['id']}/disable", headers=_csrf(c))
        assert r.status_code == 409

        # Robin signs in with the temporary password and must choose their own.
        await _login(c, local, temporary)
        assert (await c.get("/api/v1/auth/me")).json()["must_change_password"] is True
        r = await c.get("/api/v1/mailbox")
        assert r.status_code == 403 and r.json()["detail"] == "password_change_required"
        r = await c.post(
            "/api/v1/auth/password", json={"new_password": temporary}, headers=_csrf(c)
        )
        assert r.status_code == 422  # not the temporary one
        r = await c.post(
            "/api/v1/auth/password", json={"new_password": NEW_PASSWORD}, headers=_csrf(c)
        )
        assert r.status_code == 204, r.text
        link = (await c.get("/api/v1/mailbox")).json()
        assert link["linked"] and link["email_address"] == address  # their own, not admin's
        assert (await c.get("/api/v1/admin/users")).status_code == 403
        local_source = {"host": "127.0.0.1", "port": 1143, "username": "x", "password": "x"}
        r = await c.post("/api/v1/imports/check", json=local_source, headers=_csrf(c))
        assert r.status_code == 403
        token = (await c.post("/api/v1/tokens", json={"name": "script"}, headers=_csrf(c))).json()[
            "token"
        ]
        bearer = {"Authorization": f"Bearer {token}"}

        # An exception lets Robin import from the local network.
        await _login(c, "admin", PASSWORD)
        r = await c.put(
            f"/api/v1/admin/users/{robin['id']}/policies/import.local_network",
            json={"exception": {"allowed": True}},
            headers=_csrf(c),
        )
        assert r.status_code == 200, r.text
        mine = next(x for x in r.json() if x["key"] == "import.local_network")
        assert mine["exception"] == {"allowed": True} and mine["policy"] is None
        # The administrator imports into Robin's mailbox.
        r = await c.post(
            "/api/v1/imports",
            params={"for_account": robin["account_id"]},
            json={"host": "imap.example.com", "username": "robin", "password": "x", "name": "old"},
            headers=_csrf(c),
        )
        assert r.status_code == 201, r.text

        await _login(c, local, NEW_PASSWORD)
        r = await c.post("/api/v1/imports/check", json=local_source, headers=_csrf(c))
        assert r.status_code != 403  # allowed now (nothing listens there, so it fails later)
        assert [j["name"] for j in (await c.get("/api/v1/imports")).json()] == ["old"]
        assert (await c.get("/api/v1/auth/me", headers=bearer)).is_success

        # Disabled: Robin's session and token stop working at once.
        robin_cookies = dict(c.cookies)
        await _login(c, "admin", PASSWORD)
        r = await c.post(f"/api/v1/admin/users/{robin['id']}/disable", headers=_csrf(c))
        assert r.status_code == 200 and r.json()["disabled"]
        admin_cookies = dict(c.cookies)
        c.cookies.clear()
        assert (await c.get("/api/v1/auth/me", headers=bearer)).status_code == 401
        c.cookies.update(robin_cookies)
        assert (await c.get("/api/v1/auth/me")).status_code == 401
        c.cookies.clear()
        r = await c.post("/api/v1/auth/login", json={"username": local, "password": NEW_PASSWORD})
        assert r.status_code == 401 and "Incorrect" in r.json()["detail"]
        c.cookies.update(admin_cookies)
        assert (
            await c.post(f"/api/v1/admin/users/{robin['id']}/enable", headers=_csrf(c))
        ).is_success

        # A reset password: a temporary one again.
        again = secrets.token_urlsafe(12)
        r = await c.post(
            f"/api/v1/admin/users/{robin['id']}/password",
            json={"password": again},
            headers=_csrf(c),
        )
        assert r.status_code == 200 and r.json()["must_change_password"]

        # Removed, keeping the mailbox: it's still on the mail server, and can be linked.
        r = await c.delete(
            f"/api/v1/admin/users/{robin['id']}",
            params={"mailbox": "keep", "confirm": "someone else"},
            headers=_csrf(c),
        )
        assert r.status_code == 422
        r = await c.delete(
            f"/api/v1/admin/users/{robin['id']}",
            params={"mailbox": "keep", "confirm": local},
            headers=_csrf(c),
        )
        assert r.status_code == 204, r.text
        assert await stalwart.find_account(jmap, address) is not None
        assert address in (await c.get("/api/v1/mailbox/setup")).json()["existing"]
        r = await c.post(
            "/api/v1/admin/users",
            json={"name": "Robin", "username": local, "password": temporary,
                  "mailbox": {"kind": "existing", "address": address}},
            headers=_csrf(c),
        )  # fmt: skip
        assert r.status_code == 201, r.text
        robin = r.json()
        assert robin["email_address"] == address

        # Removed with the mailbox: gone from the mail server too.
        r = await c.delete(
            f"/api/v1/admin/users/{robin['id']}",
            params={"mailbox": "delete", "confirm": local},
            headers=_csrf(c),
        )
        assert r.status_code == 204, r.text
        assert await stalwart.find_account(jmap, address) is None
        assert [p["username"] for p in (await c.get("/api/v1/admin/users")).json()] == ["admin"]
    finally:
        leftover = await stalwart.find_account(jmap, address)
        if leftover is not None:
            await stalwart.delete_account(jmap, leftover.id)
