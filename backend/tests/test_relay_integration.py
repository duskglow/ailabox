"""Setting up an outgoing relay in Stalwart through the API, then removing it.

The relay is an invented host; nothing is sent. Stalwart's original routing is put back
afterwards whatever happens.
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from ailabox.jmap.client import JmapClient
from ailabox.stalwart import ADMIN_USING, RELAY_ROUTE, _get_all, admin_account_id
from tests.conftest import STALWART
from tests.test_stalwart_integration import PASSWORD, _csrf

pytestmark = [pytest.mark.db, pytest.mark.stalwart]


async def _route_expr(jmap: JmapClient) -> dict[str, Any]:
    admin = await admin_account_id(jmap)
    got = await jmap.call(
        "x:MtaOutboundStrategy/get",
        {"accountId": admin, "ids": ["singleton"], "properties": ["route"]},
        ADMIN_USING,
    )
    expr: dict[str, Any] = got["list"][0]["route"]
    return expr


async def test_relay_settings(app_client: AsyncClient) -> None:
    c = app_client
    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    jmap = JmapClient(STALWART["url"], STALWART["user"], STALWART["password"])
    # The test server may be someone's working mail server. If outgoing mail already goes
    # through a relay, or anywhere but direct delivery, leave it alone: this test replaces
    # and then deletes the relay, and the relay's password can't be read back.
    existing = [x for x in await _get_all(jmap, "MtaRoute") if x.get("name") == RELAY_ROUTE]
    if existing or (await _route_expr(jmap)).get("else") != "'mx'":
        await jmap.aclose()
        pytest.skip("this Stalwart already has outgoing routing set up; not touching it")
    admin = await admin_account_id(jmap)
    original = await _route_expr(jmap)
    try:
        assert (await c.get("/api/v1/admin/relay")).json()["configured"] is False
        bad = await c.put(
            "/api/v1/admin/relay",
            json={"host": "smtp.relay.example", "spf": "v=spf1 bad"},
            headers=_csrf(c),
        )
        assert bad.status_code == 422
        r = await c.put(
            "/api/v1/admin/relay",
            json={
                "host": "SMTP.Relay.Example",
                "port": 587,
                "username": "relay-user",
                "password": "invented-relay-password",
                "spf": "include:spf.relay.example",
            },
            headers=_csrf(c),
        )
        assert r.status_code == 200, r.text
        assert r.json() == {
            "configured": True,
            "active": True,
            "host": "smtp.relay.example",
            "port": 587,
            "implicit_tls": False,
            "username": "relay-user",
            "has_password": True,
            "spf": "include:spf.relay.example",
        }
        expr = await _route_expr(jmap)
        assert expr["else"] == f"'{RELAY_ROUTE}'"
        assert expr.get("match") == original.get("match")  # local delivery untouched

        # Changing other settings keeps the stored password.
        r = await c.put(
            "/api/v1/admin/relay",
            json={"host": "smtp.relay.example", "port": 465, "implicit_tls": True,
                  "username": "relay-user", "spf": "include:spf.relay.example"},
            headers=_csrf(c),
        )  # fmt: skip
        assert r.json()["has_password"] is True and r.json()["port"] == 465
        routes = [x for x in await _get_all(jmap, "MtaRoute") if x.get("name") == RELAY_ROUTE]
        assert len(routes) == 1

        # The domains' SPF records now allow the relay.
        domains = (await c.get("/api/v1/admin/domains")).json()["domains"]
        spf = [
            rec["value"]
            for d in domains
            for rec in d["records"]
            if rec["value"].startswith("v=spf1")
        ]
        assert spf and all("include:spf.relay.example" in v for v in spf)

        r = await c.delete("/api/v1/admin/relay", headers=_csrf(c))
        assert r.json()["configured"] is False
        assert (await _route_expr(jmap))["else"] == "'mx'"
        assert not [x for x in await _get_all(jmap, "MtaRoute") if x.get("name") == RELAY_ROUTE]
    finally:
        await jmap.call(
            "x:MtaOutboundStrategy/set",
            {"accountId": admin, "update": {"singleton": {"route": original}}},
            ADMIN_USING,
        )
        await jmap.call(
            "x:Action/set",
            {"accountId": admin, "create": {"a": {"@type": "ReloadSettings"}}},
            ADMIN_USING,
        )
        leftover = [
            x["id"] for x in await _get_all(jmap, "MtaRoute") if x.get("name") == RELAY_ROUTE
        ]
        if leftover:
            await jmap.call(
                "x:MtaRoute/set", {"accountId": admin, "destroy": leftover}, ADMIN_USING
            )
        await jmap.aclose()
