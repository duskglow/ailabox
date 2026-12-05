"""Administration → Mail server through the API, against the test Stalwart.

Blocks and allows documentation addresses only, and puts everything it changes back.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from ailabox import stalwart
from ailabox.jmap.client import JmapClient
from tests.conftest import STALWART
from tests.test_stalwart_integration import PASSWORD, _csrf

pytestmark = [pytest.mark.db, pytest.mark.stalwart]

BASE = "/api/v1/admin/mailserver"


async def test_mail_server_admin(app_client: AsyncClient) -> None:
    c = app_client
    assert (await c.get(f"{BASE}/blocked")).status_code == 401
    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    h = _csrf(c)
    jmap = JmapClient(STALWART["url"], STALWART["user"], STALWART["password"])
    rules_before = await stalwart.ban_rules(jmap)
    listeners_before = {x.id: x for x in await stalwart.list_listeners(jmap)}
    made: list[str] = []
    try:
        # Blocking: bad input, a network with an expiry, and lifting it again.
        r = await c.post(f"{BASE}/blocked", json={"address": "not-an-ip"}, headers=h)
        assert r.status_code == 422
        r = await c.post(
            f"{BASE}/blocked", json={"address": "203.0.113.0/28", "hours": 1}, headers=h
        )
        assert r.status_code == 200, r.text
        entry = next(e for e in r.json() if e["address"] == "203.0.113.0/28")
        made.append(entry["id"])
        assert entry["reason"] == "manual" and entry["expires_at"] and entry["internal"]
        r = await c.post(f"{BASE}/blocked/remove", json={"ids": [entry["id"]]}, headers=h)
        assert r.status_code == 200
        assert all(e["id"] != entry["id"] for e in r.json())

        # Never banned.
        r = await c.post(
            f"{BASE}/allowed", json={"address": "198.51.100.7/32", "note": "test"}, headers=h
        )
        allowed = next(e for e in r.json() if e["address"] == "198.51.100.7")
        assert allowed["reason"] == "test"
        r = await c.post(f"{BASE}/allowed/remove", json={"ids": [allowed["id"]]}, headers=h)
        assert all(e["id"] != allowed["id"] for e in r.json())

        # Ban rules round trip.
        rules = (await c.get(f"{BASE}/ban-rules")).json()
        assert set(rules) == {"auth", "abuse", "loiter", "scan"}
        rules["scan"] = {"count": 50, "per_ms": 86_400_000, "ban_ms": 3_600_000}
        rules["loiter"] = {"count": None, "per_ms": None, "ban_ms": None}
        r = await c.put(f"{BASE}/ban-rules", json=rules, headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["scan"] == rules["scan"]
        assert r.json()["loiter"]["count"] is None

        # A relay's address trusted on port 25, then put back.
        out = (await c.get(f"{BASE}/listeners")).json()
        smtp = next(x for x in out["listeners"] if x["port"] == 25)
        r = await c.put(
            f"{BASE}/listeners/{smtp['id']}/proxies",
            json={"networks": ["100.64.0.5", "100.64.0.5/32", " "]},
            headers=h,
        )
        assert r.status_code == 200, r.text
        assert next(x for x in r.json()["listeners"] if x["port"] == 25)["trusted_proxies"] == [
            "100.64.0.5"
        ]
        bad = await c.put(
            f"{BASE}/listeners/{smtp['id']}/proxies", json={"networks": ["nope"]}, headers=h
        )
        assert bad.status_code == 422

        # Port 587, added once.
        had_587 = any(x.port == 587 for x in listeners_before.values())
        r = await c.post(f"{BASE}/listeners/submission", headers=h)
        assert r.status_code == 200
        assert sum(x["port"] == 587 for x in r.json()["listeners"]) == 1
        r = await c.post(f"{BASE}/listeners/submission", headers=h)
        assert sum(x["port"] == 587 for x in r.json()["listeners"]) == 1
        if not had_587:
            made_587 = next(x["id"] for x in r.json()["listeners"] if x["port"] == 587)
            await stalwart._set(jmap, "NetworkListener", {"destroy": [made_587]})

        # Status and logs work with no log folder (the test server shares none).
        status = (await c.get(f"{BASE}/status", params={"fresh": True})).json()
        codes = {p["code"] for p in status["problems"]}
        assert ("no_submission" in codes) == (not had_587)
        assert "no_logs" in codes
        logs = (await c.get(f"{BASE}/logs")).json()
        assert logs["available"] is False and logs["entries"] == []
    finally:
        await stalwart.set_ban_rules(jmap, rules_before)
        for x in listeners_before.values():
            await stalwart.set_listener_proxies(jmap, x.id, x.trusted_proxies)
        leftover = [e.id for e in await stalwart.list_blocked(jmap) if e.id in made]
        if leftover:
            await stalwart.unblock(jmap, leftover)
        restored = await stalwart.ban_rules(jmap)
        await jmap.aclose()
    assert restored == rules_before
