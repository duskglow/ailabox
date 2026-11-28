"""First run against Stalwart: create a mailbox (and its new domain) from Ailabox."""

from __future__ import annotations

import secrets

import pytest
from httpx import AsyncClient

from ailabox.jmap.client import JmapClient
from ailabox.stalwart import (
    ADMIN_USING,
    admin_account_id,
    delete_domain,
    find_account,
    list_domains,
)
from tests.conftest import STALWART
from tests.test_stalwart_integration import DOMAIN, PASSWORD, _csrf

pytestmark = [pytest.mark.db, pytest.mark.stalwart]


async def test_create_mailbox_with_new_domain(app_client: AsyncClient) -> None:
    c = app_client
    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text

    setup = (await c.get("/api/v1/mailbox/setup")).json()
    assert DOMAIN in setup["domains"] and setup["suggested_domain"]

    domain = f"itg{secrets.token_hex(3)}.test"
    address = f"Me@{domain.upper()}"  # normalised to lower case
    mail_password = secrets.token_urlsafe(16)
    r = await c.post(
        "/api/v1/mailbox/create",
        json={"address": address, "password": "short"},
        headers=_csrf(c),
    )
    assert r.status_code == 422
    r = await c.post(
        "/api/v1/mailbox/create",
        json={"address": "not an address", "password": mail_password},
        headers=_csrf(c),
    )
    assert r.status_code == 422

    jmap = JmapClient(STALWART["url"], STALWART["user"], STALWART["password"])
    try:
        r = await c.post(
            "/api/v1/mailbox/create",
            json={"address": address, "password": mail_password},
            headers=_csrf(c),
        )
        assert r.status_code == 200, r.text
        made = r.json()
        assert made["domain"] == domain and made["domain_added"] is True
        assert made["link"]["linked"] is True
        assert made["link"]["email_address"] == f"me@{domain}"
        assert (await c.get("/api/v1/mailbox")).json()["linked"] is True

        # Mail apps sign in with the address and the chosen password.
        own = JmapClient(STALWART["url"], f"me@{domain}", mail_password)
        try:
            assert (await own.session()).primary_accounts
        finally:
            await own.aclose()

        # The new domain has its DKIM keys and DNS records.
        records = (await c.get("/api/v1/admin/domains")).json()["domains"]
        mine = next(d for d in records if d["name"] == domain)
        assert any("._domainkey." in rec["name"] for rec in mine["records"])

        r = await c.post(
            "/api/v1/mailbox/create",
            json={"address": f"other@{domain}", "password": mail_password},
            headers=_csrf(c),
        )
        assert r.status_code == 409
    finally:
        found = await find_account(jmap, f"me@{domain}")
        admin = await admin_account_id(jmap)
        if found:
            await jmap.call(
                "x:Account/set", {"accountId": admin, "destroy": [found.id]}, ADMIN_USING
            )
        for d in await list_domains(jmap):
            if d.name == domain:
                await delete_domain(jmap, d.id)
        await jmap.aclose()


async def test_create_mailbox_address_in_use(app_client: AsyncClient) -> None:
    """An address that's already on the server is refused, and no new domain is left behind."""
    c = app_client
    await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    jmap = JmapClient(STALWART["url"], STALWART["user"], STALWART["password"])
    admin = await admin_account_id(jmap)
    domain_id = next(d.id for d in await list_domains(jmap) if d.name == DOMAIN)
    name = "itg" + secrets.token_hex(4)
    made = await jmap.call(
        "x:Account/set",
        {
            "accountId": admin,
            "create": {
                "u": {
                    "@type": "User",
                    "name": name,
                    "domainId": domain_id,
                    "credentials": {
                        "0": {"@type": "Password", "secret": secrets.token_urlsafe(16)}
                    },
                }
            },
        },
        ADMIN_USING,
    )
    account = made["created"]["u"]["id"]
    try:
        assert f"{name}@{DOMAIN}" in (await c.get("/api/v1/mailbox/setup")).json()["existing"]
        r = await c.post(
            "/api/v1/mailbox/create",
            json={"address": f"{name}@{DOMAIN}", "password": secrets.token_urlsafe(16)},
            headers=_csrf(c),
        )
        assert r.status_code == 409, r.text
        assert "already on this server" in r.json()["detail"]
        assert (await c.get("/api/v1/mailbox")).json()["linked"] is False
    finally:
        await jmap.call("x:Account/set", {"accountId": admin, "destroy": [account]}, ADMIN_USING)
        await jmap.aclose()
