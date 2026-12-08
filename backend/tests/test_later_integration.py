"""End-to-end snooze, send later and preferences against Stalwart."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import update

from ailabox.jmap.client import JmapClient
from tests.test_stalwart_integration import PASSWORD, _csrf, stalwart_account

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]

SUBMIT = (
    "urn:ietf:params:jmap:core",
    "urn:ietf:params:jmap:mail",
    "urn:ietf:params:jmap:submission",
)


async def _setup(c: AsyncClient, address: str) -> None:
    await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    r = await c.post("/api/v1/mailbox", json={"address": address}, headers=_csrf(c))
    assert r.status_code == 200, r.text


async def _boxes(c: AsyncClient) -> dict[str, str]:
    return {b["role"]: b["id"] for b in (await c.get("/api/v1/mailboxes")).json() if b["role"]}


async def _threads(c: AsyncClient, mailbox_id: str) -> list[dict[str, Any]]:
    page = (await c.get("/api/v1/conversations", params={"mailbox_id": mailbox_id})).json()
    return list(page["items"])


async def test_snooze_wake_and_reply(
    app_client: AsyncClient, stalwart_account: tuple[JmapClient, str, str]
) -> None:
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, Snooze
    from ailabox.mail import later
    from ailabox.sync.engine import AccountSync

    jmap, jmap_account, address = stalwart_account
    c = app_client
    await _setup(c, address)
    sessions = db_engine.session_factory()
    async with sessions() as db:
        account = (await db.execute(Account.__table__.select())).first()
        assert account is not None
    syncer = AccountSync(jmap, sessions, account.id, jmap_account)
    await syncer.sync()

    boxes = await _boxes(c)
    inbox_threads = await _threads(c, boxes["inbox"])
    first, second = inbox_threads[0], inbox_threads[1]

    # Validation.
    past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    r = await c.post(
        "/api/v1/snooze",
        json={"thread_ids": [first["thread_id"]], "until": past},
        headers=_csrf(c),
    )
    assert r.status_code == 422

    until = datetime.now(UTC) + timedelta(hours=3)
    r = await c.post(
        "/api/v1/snooze",
        json={"thread_ids": [first["thread_id"], second["thread_id"]], "until": until.isoformat()},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated"] >= 2
    boxes = await _boxes(c)
    assert "snoozed" in boxes, "the Snoozed folder is created on first use"
    in_inbox = {t["thread_id"] for t in await _threads(c, boxes["inbox"])}
    assert first["thread_id"] not in in_inbox and second["thread_id"] not in in_inbox
    snoozed = {t["thread_id"]: t for t in await _threads(c, boxes["snoozed"])}
    assert snoozed[first["thread_id"]]["snoozed_until"] is not None
    detail = (await c.get(f"/api/v1/messages/{first['message_id']}")).json()
    assert detail["snoozed_until"] is not None
    found = (await c.get("/api/v1/search", params={"q": "in:snoozed"})).json()
    assert {i["thread_id"] for i in found["items"]} >= {first["thread_id"], second["thread_id"]}

    # Not due yet: nothing happens.
    await later.run_due(jmap, sessions, account.id, jmap_account)
    assert first["thread_id"] not in {t["thread_id"] for t in await _threads(c, boxes["inbox"])}

    # Due: back in the inbox, unread, and the snooze is gone.
    async with sessions() as db:
        await db.execute(
            update(Snooze)
            .where(Snooze.thread_jmap_id == first["thread_id"])
            .values(wake_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()
    woke = await later.run_due(jmap, sessions, account.id, jmap_account)
    assert woke == 1
    back = {t["thread_id"]: t for t in await _threads(c, boxes["inbox"])}
    assert first["thread_id"] in back and back[first["thread_id"]]["unread"] is True
    assert back[first["thread_id"]]["snoozed_until"] is None
    assert second["thread_id"] not in back

    # Unsnooze by hand.
    r = await c.post(
        "/api/v1/snooze/cancel", json={"thread_ids": [second["thread_id"]]}, headers=_csrf(c)
    )
    assert r.status_code == 200, r.text
    assert second["thread_id"] in {t["thread_id"] for t in await _threads(c, boxes["inbox"])}

    # Moving a snoozed conversation out by hand drops the snooze (after it settles).
    await c.post(
        "/api/v1/snooze",
        json={"thread_ids": [second["thread_id"]], "until": until.isoformat()},
        headers=_csrf(c),
    )
    r = await c.post(
        "/api/v1/messages/actions",
        json={"action": "inbox", "thread_ids": [second["thread_id"]]},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    async with sessions() as db:
        await db.execute(
            update(Snooze).values(created_at=datetime.now(UTC) - timedelta(minutes=10))
        )
        await db.commit()
    await later.run_due(jmap, sessions, account.id, jmap_account)
    async with sessions() as db:
        assert (await db.get(Snooze, (account.id, second["thread_id"]))) is None

    # A reply in a snoozed conversation brings it back early.
    await c.post(
        "/api/v1/snooze",
        json={"thread_ids": [first["thread_id"]], "until": until.isoformat()},
        headers=_csrf(c),
    )
    async with sessions() as db:
        from ailabox.db.models import Message

        original = await db.get(Message, first["message_id"])
        assert original is not None and original.message_id_header
        await db.execute(update(Snooze).values(created_at=datetime.now(UTC) - timedelta(minutes=1)))
        await db.commit()
    reply = EmailMessage()
    reply["From"], reply["To"] = "Someone <someone@example.com>", address
    reply["Subject"] = f"Re: {original.subject}"
    reply["Message-ID"] = make_msgid(domain="example.com")
    reply["In-Reply-To"] = reply["References"] = f"<{original.message_id_header.strip('<>')}>"
    reply["Date"] = format_datetime(datetime.now(UTC))
    reply.set_content("Following up.")
    blob = await jmap.upload(jmap_account, bytes(reply), "message/rfc822")
    await jmap.call(
        "Email/import",
        {
            "accountId": jmap_account,
            "emails": {
                "r": {
                    "blobId": blob["blobId"],
                    "mailboxIds": {await _jmap_role(jmap, jmap_account, "inbox"): True},
                    "receivedAt": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                }
            },
        },
    )
    await syncer.sync()
    assert await later.run_due(jmap, sessions, account.id, jmap_account) == 1
    async with sessions() as db:
        assert (await db.get(Snooze, (account.id, first["thread_id"]))) is None
    thread = (await c.get(f"/api/v1/threads/{first['thread_id']}")).json()
    assert len(thread) >= 2, "the reply joined the conversation"
    head = next(m for m in thread if m["id"] == first["message_id"])
    assert boxes["inbox"] in head["mailbox_ids"]


async def test_send_later_and_preferences(
    app_client: AsyncClient, stalwart_account: tuple[JmapClient, str, str]
) -> None:
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, ScheduledSend
    from ailabox.mail import later
    from ailabox.sync.engine import AccountSync

    jmap, jmap_account, address = stalwart_account
    c = app_client
    await _setup(c, address)
    sessions = db_engine.session_factory()
    async with sessions() as db:
        account = (await db.execute(Account.__table__.select())).first()
        assert account is not None
    await AccountSync(jmap, sessions, account.id, jmap_account).sync()

    # Preferences.
    assert (await c.get("/api/v1/preferences")).json() == {
        "undo_seconds": 10,
        "conversations": True,
        "first_view": "mail",
    }
    r = await c.patch("/api/v1/preferences", json={"undo_seconds": 0}, headers=_csrf(c))
    assert r.json() == {"undo_seconds": 0, "conversations": True, "first_view": "mail"}
    r = await c.patch("/api/v1/preferences", json={"undo_seconds": 7}, headers=_csrf(c))
    assert r.status_code == 422

    me = (await c.get("/api/v1/identities")).json()[0]
    compose = {
        "identity_id": me["id"],
        "to": [{"email": address}],
        "subject": "Scheduled hello",
        "html": "<p>Later.</p>",
    }
    too_far = (datetime.now(UTC) + timedelta(days=40)).isoformat()
    r = await c.post("/api/v1/send", json={**compose, "send_at": too_far}, headers=_csrf(c))
    assert r.status_code == 422

    at = datetime.now(UTC) + timedelta(days=2)
    r = await c.post("/api/v1/send", json={**compose, "send_at": at.isoformat()}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    sent = r.json()
    assert abs(datetime.fromisoformat(sent["send_at"]) - at) < timedelta(seconds=2)
    boxes = await _boxes(c)
    assert "scheduled" in boxes
    waiting = await _threads(c, boxes["scheduled"])
    assert [t["subject"] for t in waiting] == ["Scheduled hello"]
    assert waiting[0]["send_at"] is not None
    listed = (await c.get("/api/v1/scheduled")).json()
    assert [s["submission_id"] for s in listed] == [sent["submission_id"]]
    detail = (await c.get(f"/api/v1/messages/{sent['message_id']}")).json()
    assert detail["scheduled"]["submission_id"] == sent["submission_id"]

    # Not due: the worker leaves it alone.
    await later.run_due(jmap, sessions, account.id, jmap_account)
    assert len((await c.get("/api/v1/scheduled")).json()) == 1

    # Cancel and edit: back to a draft, no longer scheduled.
    r = await c.post(f"/api/v1/send/{sent['submission_id']}/cancel", headers=_csrf(c))
    assert r.status_code == 200, r.text
    assert (await c.get("/api/v1/scheduled")).json() == []
    draft = (await c.get(f"/api/v1/drafts/{r.json()['draft_id']}")).json()
    assert draft["subject"] == "Scheduled hello"

    # Schedule it again, then delete it from Scheduled: the worker cancels the send.
    r = await c.post(
        "/api/v1/send",
        json={**compose, "draft_id": r.json()["draft_id"], "send_at": at.isoformat()},
        headers=_csrf(c),
    )
    again = r.json()
    await c.post(
        "/api/v1/messages/actions",
        json={"action": "trash", "message_ids": [again["message_id"]]},
        headers=_csrf(c),
    )
    await later.run_due(jmap, sessions, account.id, jmap_account)
    assert (await c.get("/api/v1/scheduled")).json() == []
    got = await jmap.call(
        "EmailSubmission/get", {"accountId": jmap_account, "ids": [again["submission_id"]]}, SUBMIT
    )
    assert got["list"][0]["undoStatus"] == "canceled"

    # Once the server has sent a scheduled message, the worker moves it to Sent. (Here a
    # message sent at once stands in for one whose time has come.)
    r = await c.post("/api/v1/send", json={**compose, "subject": "Already gone"}, headers=_csrf(c))
    now_sent = r.json()
    async with sessions() as db:
        from ailabox.db.models import Message

        email_jmap = (await db.get(Message, now_sent["message_id"])).jmap_id  # type: ignore[union-attr]
    await jmap.call(
        "Email/set",
        {
            "accountId": jmap_account,
            "update": {
                email_jmap: {
                    f"mailboxIds/{await _jmap_role(jmap, jmap_account, 'sent')}": None,
                    f"mailboxIds/{await _jmap_role(jmap, jmap_account, 'scheduled')}": True,
                }
            },
        },
    )
    async with sessions() as db:
        db.add(
            ScheduledSend(
                account_id=account.id,
                submission_id=now_sent["submission_id"],
                email_jmap_id=email_jmap,
                thread_jmap_id="t",
                send_at=datetime.now(UTC) - timedelta(seconds=5),
            )
        )
        await db.commit()
    for _ in range(20):  # wait for the server to finish sending
        st = await jmap.call(
            "EmailSubmission/get",
            {"accountId": jmap_account, "ids": [now_sent["submission_id"]]},
            SUBMIT,
        )
        if st["list"] and st["list"][0]["undoStatus"] == "final":
            break
        await asyncio.sleep(0.5)
    assert st["list"][0]["undoStatus"] == "final", st
    await AccountSync(jmap, sessions, account.id, jmap_account).sync()
    await later.run_due(jmap, sessions, account.id, jmap_account)
    got = await jmap.call(
        "Email/get", {"accountId": jmap_account, "ids": [email_jmap], "properties": ["mailboxIds"]}
    )
    assert list(got["list"][0]["mailboxIds"]) == [await _jmap_role(jmap, jmap_account, "sent")]
    async with sessions() as db:
        assert (await db.get(ScheduledSend, (account.id, now_sent["submission_id"]))) is None


async def _jmap_role(jmap: JmapClient, account: str, role: str) -> str:
    boxes = await jmap.call("Mailbox/get", {"accountId": account, "ids": None})
    return next(b["id"] for b in boxes["list"] if b["role"] == role)
