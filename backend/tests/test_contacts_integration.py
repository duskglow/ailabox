"""End-to-end contacts against Stalwart: create, edit, search, suggest, import, export."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from ailabox.jmap.client import CONTACTS, CORE, JmapClient
from tests.test_addresses_integration import _setup
from tests.test_stalwart_integration import _csrf, stalwart_account

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]

VCARDS = (
    b"BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Bob Import\r\nEMAIL;TYPE=home:bob.import@example.org\r\n"
    b"TEL;TYPE=cell:+1 555 0101\r\nADR:;;1 Example Road;Exampleton;;;\r\nEND:VCARD\r\n"
    b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ada Again\r\nN:Again;Ada;;;\r\n"
    b"EMAIL:ADA.CONTACT@example.com\r\nEND:VCARD\r\n"
)


async def test_contacts(
    app_client: AsyncClient, stalwart_account: tuple[JmapClient, str, str]
) -> None:
    from ailabox.contacts.sync import ContactSync
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account

    jmap, jmap_account, address = stalwart_account
    c = app_client
    await _setup(c, address)
    sessions = db_engine.session_factory()
    async with sessions() as db:
        account = (await db.execute(Account.__table__.select())).first()
        assert account is not None

    assert (await c.get("/api/v1/contacts")).json() == {"contacts": [], "total": 0}

    # Create.
    r = await c.post(
        "/api/v1/contacts",
        json={
            "name": "Ada Contact",
            "emails": [{"address": "ada.contact@example.com", "label": "work"}],
            "phones": [{"number": "+1 555 0100", "label": "mobile"}],
            "organization": "Example Co",
        },
        headers=_csrf(c),
    )
    assert r.status_code == 201, r.text
    ada = r.json()
    assert ada["display_name"] == "Ada Contact"
    assert ada["emails"] == [{"address": "ada.contact@example.com", "label": "work"}]
    bad = await c.post("/api/v1/contacts", json={"notes": "nobody"}, headers=_csrf(c))
    assert bad.status_code == 422

    # Another app adds a postal address; Ailabox's edit keeps it.
    await jmap.call(
        "ContactCard/set",
        {
            "accountId": jmap_account,
            "update": {
                ada["id"]: {"addresses": {"a1": {"@type": "Address", "full": "1 Example Street"}}}
            },
        },
        (CORE, CONTACTS),
    )
    r = await c.put(
        f"/api/v1/contacts/{ada['id']}",
        json={**ada, "title": "Engineer", "phones": []},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    assert (r.json()["title"], r.json()["phones"], r.json()["other"]) == (
        "Engineer",
        [],
        ["postal addresses"],
    )

    # Search, lookup and suggestions (contacts before people from mail).
    listed = (await c.get("/api/v1/contacts", params={"q": "example co"})).json()
    assert [x["name"] for x in listed["contacts"]] == ["Ada Contact"]
    found = await c.get("/api/v1/contacts/lookup", params={"email": "ADA.contact@example.com"})
    assert found.json()["id"] == ada["id"]
    none = await c.get("/api/v1/contacts/lookup", params={"email": "nobody@example.com"})
    assert none.json() is None
    sugg = (await c.get("/api/v1/contacts/suggest", params={"q": "ada"})).json()
    assert sugg[0] == {"name": "Ada Contact", "email": "ada.contact@example.com", "contact": True}
    by_word = (await c.get("/api/v1/contacts/suggest", params={"q": "contact@exa"})).json()
    assert by_word and by_word[0]["email"] == "ada.contact@example.com"  # partial matches work

    # Import a vCard file: the duplicate (same address, different case) is skipped.
    r = await c.post(
        "/api/v1/contacts/import",
        files={"file": ("contacts.vcf", VCARDS, "text/vcard")},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"added": 1, "skipped": 1}
    names = [x["name"] for x in (await c.get("/api/v1/contacts")).json()["contacts"]]
    assert names == ["Ada Contact", "Bob Import"]
    bob = (await c.get("/api/v1/contacts", params={"q": "bob"})).json()["contacts"][0]
    detail = (await c.get(f"/api/v1/contacts/{bob['id']}")).json()
    assert detail["phones"] == [{"number": "+1 555 0101", "label": "mobile"}]
    assert detail["other"] == ["postal addresses"]
    not_vcard = await c.post(
        "/api/v1/contacts/import",
        files={"file": ("x.vcf", b"hello", "text/vcard")},
        headers=_csrf(c),
    )
    assert not_vcard.status_code == 422

    # Export.
    out = await c.get("/api/v1/contacts/export")
    assert out.headers["content-type"].startswith("text/vcard")
    assert out.text.count("BEGIN:VCARD") == 2 and "TITLE:Engineer" in out.text

    # A change made elsewhere reaches the index on the next sync (as the worker does).
    await jmap.call(
        "ContactCard/set",
        {"accountId": jmap_account, "update": {bob["id"]: {"name": {"full": "Robert Import"}}}},
        (CORE, CONTACTS),
    )
    assert await ContactSync(jmap, sessions, account.id, jmap_account).sync()
    assert (await c.get("/api/v1/contacts", params={"q": "robert"})).json()["total"] == 1

    # Delete.
    r = await c.delete(f"/api/v1/contacts/{bob['id']}", headers=_csrf(c))
    assert r.status_code == 204
    assert (await c.get(f"/api/v1/contacts/{bob['id']}")).status_code == 404
    assert (await c.get("/api/v1/contacts")).json()["total"] == 1

    # A rebuilt index matches.
    async with sessions() as db:
        await db.execute(text("DELETE FROM sync_state WHERE data_type = 'ContactCard'"))
        await db.commit()
    assert await ContactSync(jmap, sessions, account.id, jmap_account).sync()
    assert (await c.get("/api/v1/contacts")).json()["total"] == 1
