"""End-to-end aliases and domain administration against Stalwart."""

from __future__ import annotations

import secrets

import pytest
from httpx import AsyncClient

from ailabox.jmap.client import JmapClient
from tests.test_stalwart_integration import DOMAIN, PASSWORD, _csrf, stalwart_account

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]


async def _setup(c: AsyncClient, address: str) -> None:
    await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    r = await c.post("/api/v1/mailbox", json={"address": address}, headers=_csrf(c))
    assert r.status_code == 200, r.text


async def test_aliases(
    app_client: AsyncClient, stalwart_account: tuple[JmapClient, str, str]
) -> None:
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account
    from ailabox.sync.engine import AccountSync

    jmap, jmap_account, address = stalwart_account
    c = app_client
    await _setup(c, address)
    sessions = db_engine.session_factory()
    async with sessions() as db:
        account = (await db.execute(Account.__table__.select())).first()
        assert account is not None
    await AccountSync(jmap, sessions, account.id, jmap_account).sync()

    book = (await c.get("/api/v1/addresses")).json()
    assert [(a["address"], a["primary"]) for a in book["addresses"]] == [(address, True)]
    assert DOMAIN in book["domains"]
    mine = book["addresses"][0]
    assert mine["received"] >= 1  # the fixture's mail is addressed to it

    # A random address for a site; Stalwart gives it a sending identity.
    r = await c.post(
        "/api/v1/addresses", json={"domain": DOMAIN, "site": "Shop Example!"}, headers=_csrf(c)
    )
    assert r.status_code == 201, r.text
    shop = r.json()
    local = shop["address"].split("@")[0]
    assert local.startswith("shop-example.") and len(local) == len("shop-example.") + 6
    assert shop["note"] == "Shop Example!"
    idents = {i["email"] for i in (await c.get("/api/v1/identities")).json()}
    assert shop["address"] in idents

    # A chosen name.
    name = "it-" + secrets.token_hex(3)
    r = await c.post(
        "/api/v1/addresses",
        json={"domain": DOMAIN, "local_part": name, "note": "newsletters"},
        headers=_csrf(c),
    )
    assert r.status_code == 201, r.text
    chosen = r.json()["address"]
    assert chosen == f"{name}@{DOMAIN}"

    # Mistakes.
    dup = await c.post(
        "/api/v1/addresses", json={"domain": DOMAIN, "local_part": name}, headers=_csrf(c)
    )
    assert dup.status_code == 409
    bad = await c.post(
        "/api/v1/addresses", json={"domain": DOMAIN, "local_part": "a+b"}, headers=_csrf(c)
    )
    assert bad.status_code == 422
    nodomain = await c.post(
        "/api/v1/addresses", json={"domain": "nowhere.example"}, headers=_csrf(c)
    )
    assert nodomain.status_code == 404

    # Turn it off (the server refuses mail to it), note it, turn it back on.
    r = await c.patch(
        f"/api/v1/addresses/{chosen}", json={"enabled": False, "note": "leaked"}, headers=_csrf(c)
    )
    assert r.status_code == 200, r.text
    assert (r.json()["enabled"], r.json()["note"]) == (False, "leaked")
    r = await c.patch(f"/api/v1/addresses/{chosen}", json={"enabled": True}, headers=_csrf(c))
    assert r.json()["enabled"] is True
    assert (
        await c.patch(f"/api/v1/addresses/{address}", json={"enabled": False}, headers=_csrf(c))
    ).status_code == 404, "the primary address isn't an alias"

    # Remove both.
    for a in (chosen, shop["address"]):
        r = await c.delete(f"/api/v1/addresses/{a}", headers=_csrf(c))
        assert r.status_code == 204, r.text
    book = (await c.get("/api/v1/addresses")).json()
    assert [a["address"] for a in book["addresses"]] == [address]
    idents = {i["email"] for i in (await c.get("/api/v1/identities")).json()}
    assert shop["address"] not in idents


async def test_domains(
    app_client: AsyncClient, stalwart_account: tuple[JmapClient, str, str]
) -> None:
    _, _, address = stalwart_account
    c = app_client
    await _setup(c, address)

    # Not for tokens without the admin scope.
    tok = await c.post(
        "/api/v1/tokens", json={"name": "reader", "scopes": ["mail:read"]}, headers=_csrf(c)
    )
    bearer = {"Authorization": f"Bearer {tok.json()['token']}"}
    assert (await c.get("/api/v1/admin/domains", headers=bearer)).status_code == 403

    listing = (await c.get("/api/v1/admin/domains")).json()
    assert DOMAIN in {d["name"] for d in listing["domains"]}
    assert "hostname" in listing["server"]

    name = f"nt{secrets.token_hex(4)}.test"
    bad = await c.post("/api/v1/admin/domains", json={"name": "not a domain"}, headers=_csrf(c))
    assert bad.status_code == 422
    r = await c.post("/api/v1/admin/domains", json={"name": name.upper()}, headers=_csrf(c))
    assert r.status_code == 201, r.text
    d = r.json()
    try:
        assert d["name"] == name
        kinds = {(rec["type"], rec["need"]) for rec in d["records"]}
        assert ("MX", "required") in kinds and ("TXT", "required") in kinds
        dkim = [rec for rec in d["records"] if "._domainkey." in rec["name"]]
        assert dkim and all(rec["value"].startswith("v=DKIM1") for rec in dkim)
        assert all(rec["status"] == "unchecked" for rec in d["records"])
        again = await c.post("/api/v1/admin/domains", json={"name": name}, headers=_csrf(c))
        assert again.status_code == 409

        # Catch-all on and off.
        r = await c.patch(
            f"/api/v1/admin/domains/{d['id']}", json={"catch_all": True}, headers=_csrf(c)
        )
        assert r.json()["catch_all"] == address
        r = await c.patch(
            f"/api/v1/admin/domains/{d['id']}", json={"catch_all": False}, headers=_csrf(c)
        )
        assert r.json()["catch_all"] is None

        # A .test domain isn't in public DNS, so every record is missing (or unresolvable).
        r = await c.post(f"/api/v1/admin/domains/{d['id']}/check", headers=_csrf(c))
        assert r.status_code == 200, r.text
        assert {rec["status"] for rec in r.json()["records"]} <= {"missing", "error"}

        # A domain with an address on it can't be removed.
        alias = await c.post("/api/v1/addresses", json={"domain": name}, headers=_csrf(c))
        assert alias.status_code == 201
        busy = await c.delete(f"/api/v1/admin/domains/{d['id']}", headers=_csrf(c))
        assert busy.status_code == 409
        await c.delete(f"/api/v1/addresses/{alias.json()['address']}", headers=_csrf(c))
    finally:
        gone = await c.delete(f"/api/v1/admin/domains/{d['id']}", headers=_csrf(c))
    assert gone.status_code == 204, gone.text
    assert name not in {x["name"] for x in (await c.get("/api/v1/admin/domains")).json()["domains"]}
