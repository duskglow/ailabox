"""Day View's day cards (ailabox/dayview.py, /api/v1/days), from invented records."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tests.dayview_fixture import DAY, ME
from tests.test_brief_integration import midday_zone
from tests.test_stalwart_integration import PASSWORD, _csrf


def test_window_and_readings() -> None:
    from ailabox import dayview

    now = datetime(2026, 12, 7, 12, tzinfo=ZoneInfo("UTC"))
    days, earlier = dayview.window("UTC", None, 3, now)
    assert days == [date(2026, 12, 7), date(2026, 12, 6), date(2026, 12, 5)]
    assert earlier == date(2026, 12, 5)
    days, earlier = dayview.window("UTC", earlier, 3, now)
    assert days[0] == date(2026, 12, 4)
    # Never further back than records go, and the last page says so.
    days, earlier = dayview.window("UTC", date(2026, 11, 10), 14, now)
    assert days[-1] == date(2026, 11, 8) and earlier is None
    assert dayview.window("UTC", date(2026, 11, 8), 7, now) == ([], None)
    # Days are local: 23:30 UTC on the 7th is already the 8th in Tokyo.
    late = datetime(2026, 12, 7, 23, 30, tzinfo=ZoneInfo("UTC"))
    assert dayview.window("Asia/Tokyo", None, 1, late)[0] == [date(2026, 12, 8)]

    r = dayview.reading_text
    assert r({"value": 45025.91, "unit": "USD", "delta_pct": -8.25, "window": "4h"}) == (
        "45,025.91 USD (\N{MINUS SIGN}8.25% over 4h)"
    )
    assert r({"value": 82.17, "unit": "USD", "delta_pct": None, "window": ""}) == "82.17 USD"
    assert r({"value": 100.0, "unit": "", "delta_pct": 2, "window": ""}) == "100 (+2%)"
    assert r(None) == "" and r({"value": None}) == ""
    # What models fill in when there's nothing to say.
    assert r({"value": 50000, "unit": "USD", "delta_pct": 0, "window": "none"}) == "50,000 USD"
    assert r({"value": 1, "unit": "change", "delta_pct": 5, "window": "N/A"}) == "1 change (+5%)"


pytestmark_db = pytest.mark.db


@pytestmark_db
async def test_day_cards(app_client: AsyncClient) -> None:
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, Mailbox, Message, MessageRecord

    c = app_client
    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    tz = midday_zone()
    z = ZoneInfo(tz)
    today = datetime.now(z).date()
    day = today - timedelta(days=1)
    ids: dict[str, uuid.UUID] = {}

    sessions = db_engine.session_factory()
    async with sessions() as db:
        account = await db.scalar(select(Account))
        assert account is not None
        account.jmap_account_id, account.email_address = "acct", ME
        aid = account.id
        for jmap_id, name, role in [("in", "Inbox", "inbox"), ("sp", "Spam", "junk"),
                                    ("se", "Sent", "sent")]:  # fmt: skip
            db.add(Mailbox(account_id=aid, jmap_id=jmap_id, name=name, role=role))

        def add(key: str, when: datetime, sender: str, subject: str,
                record: dict[str, Any] | None, box: str = "in", account_id: Any = None) -> None:  # fmt: skip
            m = Message(
                id=uuid.uuid4(), account_id=account_id or aid, jmap_id=key,
                thread_jmap_id=f"t-{key}", blob_id=key, mailbox_ids=[box], subject=subject,
                from_=[{"name": "", "email": sender}], received_at=when, risk_pending=False,
                to=[], cc=[], bcc=[], reply_to=[], keywords=[],
            )  # fmt: skip
            db.add(m)
            ids[key] = m.id
            if record is not None:
                fields = {"status": "classified", **record}
                if fields.get("deadline") == "next-jan-1":
                    fields["deadline"] = date(day.year + 1, 1, 1)
                db.add(MessageRecord(message_id=m.id, account_id=m.account_id,
                                     received_at=when, catalogue_version=2, **fields))  # fmt: skip

        def at(d: date, hour: float) -> datetime:
            return datetime.combine(d, time.min, tzinfo=z) + timedelta(hours=hour)

        for key, hour, sender, subject, record in DAY:
            add(key, at(day, hour), sender, subject, record)
        # The disk alert repeats: still one line in Needs you.
        disk = next(r for k, _, _, _, r in DAY if k == "disk")
        add("disk2", at(day, 13.5), "root@hal.home.example", "SMART error on /dev/sdq", disk)
        # What the footer counts and the list doesn't show, and the edges of the day.
        add("scam", at(day, 19), "billing@paypa1.example", "Verify now", {"status": "scam"})
        add("spam", at(day, 19.5), "win@prize.example", "You won", {"status": "spam"}, box="sp")
        add("unsure", at(day, 20), "hi@shop.example", "Hello there", {
            "status": "unclassified", "proposed_kind": "promotional"})  # fmt: skip
        add("norecord", at(day, 23.9), "new@site.example", "Just arrived", None)
        add("sent", at(day, 10), ME, "My reply", None, box="se")  # yours, not received
        add("before", at(day, -0.1), "x@site.example", "The day before", {
            "status": "classified", "kind": "account", "payload": "Late yesterday"})  # fmt: skip
        await db.commit()

    r = await c.get("/api/v1/days", params={"tz": tz, "count": 3})
    assert r.status_code == 200, r.text
    out = r.json()
    assert [x["day"] for x in out["cards"]] == [
        str(today), str(day), str(day - timedelta(days=1))
    ]  # fmt: skip
    assert out["earlier"] == str(day - timedelta(days=1))
    empty, card, previous = out["cards"]
    assert empty["sections"] == [] and empty["footer"] == "No mail"
    assert previous["total"] == 1  # 23:54 the day before belongs to that day

    def section(key: str) -> list[dict[str, Any]]:
        return next(s["lines"] for s in card["sections"] if s["key"] == key)

    def opened(line: dict[str, Any]) -> list[str]:
        back = {v: k for k, v in ids.items()}
        return [back[uuid.UUID(ref["message_id"])] for ref in line["refs"]]

    assert [s["key"] for s in card["sections"]] == [
        "needs_you", "watches", "accounts", "conversations", "ticker", "self", "unsorted"
    ]  # fmt: skip
    # Needs you: the disk alert (critical) first, then the two high ones, newest first.
    assert [opened(x) for x in section("needs_you")] == [["disk", "disk2"], ["device"], ["balance"]]
    assert section("needs_you")[2]["detail"] == "82.17 USD"
    # The payment service's two messages land apart: the payment in Accounts.
    accounts = section("accounts")
    assert [opened(x) for x in accounts] == [["tax"], ["stars"], ["payment"], ["autopay"]]
    assert accounts[1]["deadline"] == str(date(day.year + 1, 1, 1))
    # Two price alerts make one line with the latest reading; seven saved-search matches
    # make one line that opens all seven.
    watches = {x["label"]: x for x in section("watches")}
    assert set(watches) == {"BTC", "Saved searches"}
    assert watches["BTC"]["text"] == "BTC is down 8.25% over 4h"
    assert watches["BTC"]["detail"] == "45,025.91 USD (\N{MINUS SIGN}8.25% over 4h)"
    assert opened(watches["BTC"]) == ["btc1", "btc2"]
    assert len(watches["Saved searches"]["refs"]) == 7
    talk = section("conversations")
    assert [opened(x) for x in talk] == [["lunch"], ["giftcards"]]
    assert talk[0]["detail"] == "Are you free for lunch on Friday?"
    assert talk[1]["trust"] == "suspicious" and talk[1]["detail"] == ""
    assert [x["text"] for x in section("ticker")] == [
        "Black Friday extended; coupons expire Sunday",
        "Buy one get one, and 50% off photos with a code",
    ]
    assert section("self")[0]["text"] == "3 notes to yourself"
    assert len(section("self")[0]["refs"]) == 3
    assert [opened(x) for x in section("unsorted")] == [["norecord"], ["unsure"]]

    # The footer counts every message received that day (not what you sent).
    assert card["total"] == len(DAY) + 5
    assert card["footer"] == (
        f"{len(DAY) + 5} messages · 1 likely scam · 1 spam · 1 unclassified · 1 without a record"
    )
    assert {k: [str(ref["message_id"]) for ref in v] for k, v in card["footer_refs"].items()} == {
        "scam": [str(ids["scam"])], "spam": [str(ids["spam"])],
        "unclassified": [str(ids["unsure"])], "missing": [str(ids["norecord"])],
    }  # fmt: skip

    # Paging back reaches the end of the records' 30 days and stops.
    r = await c.get("/api/v1/days", params={"tz": tz, "count": 14, "before": out["earlier"]})
    assert len(r.json()["cards"]) == 14
    r = await c.get("/api/v1/days", params={"tz": tz, "count": 14, "before": r.json()["earlier"]})
    assert len(r.json()["cards"]) == 13 and r.json()["earlier"] is None

    # Another account's mail never shows.
    async with sessions() as db:
        other = Account(name="Other", email_address="o@else.example")
        db.add(other)
        await db.flush()
        add("theirs", at(today, 1), "x@else.example", "Not yours", None, account_id=other.id)
        await db.commit()
    r = await c.get("/api/v1/days", params={"tz": tz, "count": 1})
    assert r.json()["cards"][0]["total"] == 0


@pytestmark_db
async def test_first_view(app_client: AsyncClient) -> None:
    c = app_client
    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account

    async with db_engine.session_factory()() as db:
        account = await db.scalar(select(Account))
        assert account is not None
        account.jmap_account_id = "acct"
        await db.commit()
    assert (await c.get("/api/v1/preferences")).json()["first_view"] == "mail"
    r = await c.patch("/api/v1/preferences", json={"first_view": "days"}, headers=_csrf(c))
    assert r.status_code == 200 and r.json()["first_view"] == "days"
    assert (await c.get("/api/v1/preferences")).json()["first_view"] == "days"
    r = await c.patch("/api/v1/preferences", json={"first_view": "calendar"}, headers=_csrf(c))
    assert r.status_code == 422
