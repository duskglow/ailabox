"""End-to-end calendar against Stalwart: calendars, events, repeats, invitations.

Invitations go between the test's own throwaway accounts in the neutron.test domain,
so Stalwart delivers them locally; nothing leaves the server.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from email.message import EmailMessage
from email.utils import make_msgid
from typing import Any

import pytest
from httpx import AsyncClient

from neutron.jmap.client import CALENDARS, CORE, MAIL, JmapClient
from neutron.stalwart import ADMIN_USING, admin_account_id
from tests.test_addresses_integration import _setup
from tests.test_stalwart_integration import DOMAIN, _csrf, stalwart_account

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]

CAL = (CORE, CALENDARS)


async def _until[T](check: Callable[[], Awaitable[T | None]], seconds: float = 15) -> T:
    for _ in range(int(seconds * 4)):
        value = await check()
        if value:
            return value
        await asyncio.sleep(0.25)
    raise AssertionError("timed out waiting")


@pytest.fixture
async def guest(
    stalwart_account: tuple[JmapClient, str, str],
) -> AsyncIterator[tuple[str, str]]:
    """A second throwaway account in the test domain: (account id, address)."""
    jmap = stalwart_account[0]
    admin = await admin_account_id(jmap)
    domain = (
        await jmap.call(
            "x:Domain/query", {"accountId": admin, "filter": {"name": DOMAIN}}, ADMIN_USING
        )
    )["ids"][0]
    name = "itg" + secrets.token_hex(4)
    made = await jmap.call(
        "x:Account/set",
        {
            "accountId": admin,
            "create": {
                "u": {
                    "@type": "User",
                    "name": name,
                    "domainId": domain,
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
        yield account, f"{name}@{DOMAIN}"
    finally:
        await jmap.call("x:Account/set", {"accountId": admin, "destroy": [account]}, ADMIN_USING)


async def test_calendars_and_events(
    app_client: AsyncClient, stalwart_account: tuple[JmapClient, str, str]
) -> None:
    _, _, address = stalwart_account
    c = app_client
    await _setup(c, address)

    cals = (await c.get("/api/v1/calendars")).json()
    assert len(cals) == 1 and cals[0]["is_default"]
    default = cals[0]["id"]
    r = await c.post(
        "/api/v1/calendars", json={"name": "Work", "color": "#3b5bdb"}, headers=_csrf(c)
    )
    assert r.status_code == 201, r.text
    work = r.json()
    r = await c.patch(
        f"/api/v1/calendars/{work['id']}", json={"is_visible": False}, headers=_csrf(c)
    )
    assert r.json()["is_visible"] is False
    assert (await c.delete(f"/api/v1/calendars/{default}", headers=_csrf(c))).status_code == 409

    # A weekly event in Lisbon, four times.
    r = await c.post(
        "/api/v1/calendar/events",
        json={
            "title": "Standup",
            "location": "Room 1",
            "start": "2026-12-01T09:00:00",
            "end": "2026-12-01T09:30:00",
            "time_zone": "Europe/Lisbon",
            "recurrence": {"frequency": "weekly", "count": 4},
        },
        headers=_csrf(c),
    )
    assert r.status_code == 201, r.text
    standup = r.json()
    assert standup["recurrence"]["frequency"] == "weekly" and standup["is_organizer"]
    rng = {"start": "2026-11-30T00:00:00Z", "end": "2027-01-04T00:00:00Z", "tz": "Europe/Lisbon"}

    async def listed() -> list[dict[str, Any]]:
        return [
            e
            for e in (await c.get("/api/v1/calendar/events", params=rng)).json()
            if e["id"] == standup["id"]
        ]

    assert [e["start"][:16] for e in await listed()] == [
        "2026-12-01T09:00",
        "2026-12-08T09:00",
        "2026-12-15T09:00",
        "2026-12-22T09:00",
    ]

    # One occurrence moved and renamed; another removed.
    one = (await listed())[2]
    r = await c.put(
        f"/api/v1/calendar/events/{standup['id']}",
        params={"occurrence": one["occurrence"], "tz": "Europe/Lisbon"},
        json={
            "title": "Planning",
            "start": "2026-12-15T11:00:00",
            "end": "2026-12-15T12:00:00",
            "time_zone": "Europe/Lisbon",
            "location": "Room 1",
        },
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    assert (r.json()["title"], r.json()["occurrence"]) == ("Planning", "2026-12-15T09:00:00")
    r = await c.delete(
        f"/api/v1/calendar/events/{standup['id']}",
        params={"occurrence": "2026-12-08T09:00:00"},
        headers=_csrf(c),
    )
    assert r.status_code == 204
    assert [(e["title"], e["start"][:16]) for e in await listed()] == [
        ("Standup", "2026-12-01T09:00"),
        ("Planning", "2026-12-15T11:00"),
        ("Standup", "2026-12-22T09:00"),
    ]

    # Renaming the series keeps the changed occurrence.
    detail = (await c.get(f"/api/v1/calendar/events/{standup['id']}")).json()
    body = {
        k: detail[k]
        for k in (
            "title",
            "description",
            "location",
            "all_day",
            "start",
            "end",
            "time_zone",
            "recurrence",
        )
    }
    r = await c.put(
        f"/api/v1/calendar/events/{standup['id']}",
        json={**body, "title": "Daily-ish"},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    assert [e["title"] for e in await listed()] == ["Daily-ish", "Planning", "Daily-ish"]

    # A floating all-day event, in another calendar.
    r = await c.post(
        "/api/v1/calendar/events",
        json={
            "title": "Holiday",
            "all_day": True,
            "start": "2026-12-24T00:00:00",
            "end": "2026-12-26T00:00:00",
            "calendar_id": work["id"],
        },
        headers=_csrf(c),
    )
    assert r.status_code == 201, r.text
    holiday = [
        e
        for e in (
            await c.get("/api/v1/calendar/events", params={**rng, "tz": "America/New_York"})
        ).json()
        if e["title"] == "Holiday"
    ]
    assert holiday[0]["all_day"] and holiday[0]["calendar_ids"] == [work["id"]]
    assert (holiday[0]["start_date"], holiday[0]["end_date"]) == ("2026-12-24", "2026-12-26")

    bad = await c.post(
        "/api/v1/calendar/events",
        json={
            "title": "x",
            "start": "2026-12-01T10:00:00",
            "end": "2026-12-01T09:00:00",
            "time_zone": "UTC",
        },
        headers=_csrf(c),
    )
    assert bad.status_code == 422
    too_long = await c.get(
        "/api/v1/calendar/events",
        params={"start": "2026-01-01T00:00:00Z", "end": "2026-12-01T00:00:00Z"},
    )
    assert too_long.status_code == 422

    assert (
        await c.delete(f"/api/v1/calendar/events/{standup['id']}", headers=_csrf(c))
    ).status_code == 204
    assert await listed() == []
    assert (await c.delete(f"/api/v1/calendars/{work['id']}", headers=_csrf(c))).status_code == 204


async def test_invitations(
    app_client: AsyncClient,
    stalwart_account: tuple[JmapClient, str, str],
    guest: tuple[str, str],
) -> None:
    from neutron.db import engine as db_engine
    from neutron.db.models import Account, Message
    from neutron.sync.engine import AccountSync

    jmap, jmap_account, address = stalwart_account
    guest_account, guest_address = guest
    c = app_client
    await _setup(c, address)
    sessions = db_engine.session_factory()
    async with sessions() as db:
        account = (await db.execute(Account.__table__.select())).first()
        assert account is not None

    async def guest_events() -> list[dict[str, Any]]:
        q = await jmap.call("CalendarEvent/query", {"accountId": guest_account}, CAL)
        if not q["ids"]:
            return []
        got = await jmap.call(
            "CalendarEvent/get", {"accountId": guest_account, "ids": q["ids"]}, CAL
        )
        return list(got["list"])

    # I invite the guest: Stalwart emails them and puts it in their calendar.
    r = await c.post(
        "/api/v1/calendar/events",
        json={
            "title": "Lunch",
            "start": "2026-12-10T12:00:00",
            "end": "2026-12-10T13:00:00",
            "time_zone": "UTC",
            "guests": [guest_address],
        },
        headers=_csrf(c),
    )
    assert r.status_code == 201, r.text
    lunch = r.json()
    assert [g["email"] for g in lunch["guests"]] == [address, guest_address]
    assert lunch["guests"][0]["organizer"] and lunch["is_organizer"]
    theirs = await _until(guest_events)
    assert theirs[0]["title"] == "Lunch"

    # The guest accepts; my copy shows it.
    them = next(
        k
        for k, p in theirs[0]["participants"].items()
        if p["calendarAddress"] == f"mailto:{guest_address}"
    )
    await jmap.call(
        "CalendarEvent/set",
        {
            "accountId": guest_account,
            "sendSchedulingMessages": True,
            "update": {theirs[0]["id"]: {f"participants/{them}/participationStatus": "accepted"}},
        },
        CAL,
    )

    async def accepted() -> bool:
        e = (await c.get(f"/api/v1/calendar/events/{lunch['id']}")).json()
        return any(g["email"] == guest_address and g["status"] == "accepted" for g in e["guests"])

    await _until(accepted)

    # The guest invites me. The invitation arrives as mail; I answer from it.
    gcal = (await jmap.call("Calendar/get", {"accountId": guest_account, "ids": None}, CAL))[
        "list"
    ][0]["id"]
    await jmap.call(
        "CalendarEvent/set",
        {
            "accountId": guest_account,
            "sendSchedulingMessages": True,
            "create": {
                "e": {
                    "@type": "Event",
                    "calendarIds": {gcal: True},
                    "title": "Review",
                    "start": "2026-12-11T15:00:00",
                    "timeZone": "UTC",
                    "duration": "PT1H",
                    "participants": {
                        "o": {
                            "@type": "Participant",
                            "calendarAddress": f"mailto:{guest_address}",
                            "roles": {"owner": True, "attendee": True},
                            "participationStatus": "accepted",
                        },
                        "me": {
                            "@type": "Participant",
                            "calendarAddress": f"mailto:{address}",
                            "roles": {"attendee": True},
                            "participationStatus": "needs-action",
                            "expectReply": True,
                        },
                    },
                }
            },
        },
        CAL,
    )

    async def invitation_message() -> Message | None:
        await AccountSync(jmap, sessions, account.id, jmap_account).sync()
        async with sessions() as db:
            rows = (
                await db.execute(
                    Message.__table__.select().where(Message.subject.ilike("%Review%"))
                )
            ).all()
        return rows[0] if rows else None

    msg = await _until(invitation_message)
    detail = (await c.get(f"/api/v1/messages/{msg.id}")).json()
    assert detail["has_invitation"]
    inv = (await c.get(f"/api/v1/messages/{msg.id}/invitation")).json()
    assert (inv["method"], inv["title"], inv["organizer"]) == ("request", "Review", guest_address)
    assert inv["can_respond"] and inv["my_status"] == "needs-action" and inv["event_id"]
    r = await c.post(
        f"/api/v1/calendar/events/{inv['event_id']}/rsvp",
        json={"status": "tentative"},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    assert r.json()["my_status"] == "tentative" and not r.json()["is_organizer"]
    nope = await c.put(
        f"/api/v1/calendar/events/{inv['event_id']}",
        json={
            "title": "Mine now",
            "start": "2026-12-11T15:00:00",
            "end": "2026-12-11T16:00:00",
            "time_zone": "UTC",
        },
        headers=_csrf(c),
    )
    assert nope.status_code == 403

    async def organizer_sees_tentative() -> bool:
        for e in await guest_events():
            if e["title"] == "Review":
                return any(
                    p.get("participationStatus") == "tentative"
                    for p in e["participants"].values()
                    if p["calendarAddress"] == f"mailto:{address}"
                )
        return False

    await _until(organizer_sees_tentative)

    # An invitation that isn't in my calendar yet (imported, as from another server).
    uid = f"it-{secrets.token_hex(6)}@{DOMAIN}"
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Neutron tests//EN",
            "METHOD:REQUEST",
            "BEGIN:VEVENT",
            f"UID:{uid}",
            "DTSTAMP:20261127T000000Z",
            "DTSTART:20261212T170000Z",
            "DTEND:20261212T180000Z",
            "SUMMARY:Imported invite",
            f"ORGANIZER;CN=Guest:mailto:{guest_address}",
            f"ATTENDEE;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:{address}",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )
    mail = EmailMessage()
    mail["From"] = guest_address
    mail["To"] = address
    mail["Subject"] = "Imported invite"
    mail["Message-ID"] = make_msgid(domain=DOMAIN)
    mail.set_content("Invented invitation.")
    mail.add_alternative(ics, subtype="calendar", params={"method": "REQUEST"})
    boxes = await jmap.call("Mailbox/get", {"accountId": jmap_account, "ids": None}, (CORE, MAIL))
    inbox = next(b["id"] for b in boxes["list"] if b.get("role") == "inbox")
    blob = await jmap.upload(jmap_account, mail.as_bytes(), "message/rfc822")
    await jmap.call(
        "Email/import",
        {
            "accountId": jmap_account,
            "emails": {"m": {"blobId": blob["blobId"], "mailboxIds": {inbox: True}}},
        },
        (CORE, MAIL),
    )
    await AccountSync(jmap, sessions, account.id, jmap_account).sync()
    async with sessions() as db:
        imported = (
            await db.execute(Message.__table__.select().where(Message.subject == "Imported invite"))
        ).first()
    assert imported is not None
    inv = (await c.get(f"/api/v1/messages/{imported.id}/invitation")).json()
    assert inv["event_id"] is None and inv["can_respond"]
    r = await c.post(f"/api/v1/messages/{imported.id}/invitation/add", headers=_csrf(c))
    assert r.status_code == 200, r.text
    assert r.json()["event_id"] and r.json()["my_status"] == "needs-action"

    # A message without one.
    async with sessions() as db:
        plain = (
            await db.execute(
                Message.__table__.select().where(
                    Message.subject.not_ilike("%invite%"),
                    Message.subject.not_ilike("%Review%"),
                    Message.subject.not_ilike("%Lunch%"),
                )
            )
        ).first()
    assert plain is not None
    assert (await c.get(f"/api/v1/messages/{plain.id}/invitation")).status_code == 404
