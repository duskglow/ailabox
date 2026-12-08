"""Your own systems: which address handed a message to this server, and whether to trust it."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from ailabox.risk import sources
from tests.test_stalwart_integration import PASSWORD, _csrf

HOST = "mx.home.example"


def received(helo: str, rdns: str, ip: str, by: str = HOST) -> str:
    return (
        f" from {helo} ({rdns} [{ip}] (AS64500 Example Net, US))\r\n\t(using TLSv1.3 with "
        f"cipher TLS13_AES_256_GCM_SHA384) by {by} (Stalwart SMTP) with ESMTPS id 4C8; "
        "Sun, 6 Dec 2026 22:44:21 +0000"
    )


def test_connecting_address() -> None:
    top = received("nas.home.example", "host.isp.example", "203.0.113.7")
    assert sources.connecting_address([top], HOST) == "203.0.113.7"
    assert sources.connecting_address([top], "MX.home.example.") == "203.0.113.7"
    v6 = received("nas", "unknown", "2001:db8::5")
    assert sources.connecting_address([v6], HOST) == "2001:db8::5"
    # The HELO name is the sender's choice: an address in it means nothing.
    forged = received("[10.0.0.5]", "unknown", "198.51.100.9")
    assert sources.connecting_address([forged], HOST) == "198.51.100.9"
    # Only the topmost header counts, and only if this server wrote it (imported mail's
    # topmost is the old provider's).
    lower = received("nas", "unknown", "10.0.0.5")
    assert sources.connecting_address([], HOST) is None
    assert sources.connecting_address([received("x", "y", "10.0.0.5", "mx.other.example"),
                                       lower], HOST) is None  # fmt: skip
    assert sources.connecting_address(["from nas by mx.home.example (Stalwart SMTP)"], HOST) is None
    assert sources.connecting_address([received("x", "y", "not-an-ip")], HOST) is None
    assert sources.connecting_address([top], "") is None


def test_trusted_by() -> None:
    own = sources.TrustedSources.of(["10.0.0.0/8", "203.0.113.7"], ["home.example"])
    assert own.networks == ("10.0.0.0/8", "203.0.113.7")
    lan = [received("nas", "unknown", "10.1.2.3")]
    outside = [received("mx.bank.example", "mx.bank.example", "198.51.100.9")]

    def why(rx: list[str], domain: str, dmarc: bool) -> str | None:
        return sources.trusted_by(own, rx, HOST, domain, dmarc)

    # A trusted network: any From, DMARC or not.
    assert why(lan, "anything.example", False) == "network"
    assert why([received("x", "y", "::ffff:203.0.113.7")], "x.example", False) == "network"
    # A domain you run: only with DMARC, subdomains included.
    assert why(outside, "alerts.home.example", True) == "domain"
    assert why(outside, "home.example", False) is None
    assert why(outside, "nothome.example", True) is None
    assert why(outside, "bank.example", True) is None
    assert sources.trusted_by(sources.TrustedSources(), lan, HOST, "x.example", True) is None


def test_trusted_network_mail_isnt_called_forged() -> None:
    # A RAID card on the home network sends as the owner's own domain, unsigned: DMARC
    # fails. From a trusted network that's expected, not a forgery.
    from ailabox.db.models import Message
    from ailabox.risk import checks, scorer

    message = Message(from_=[{"email": "raid@home.example", "name": "RAID"}], subject="Degraded")
    email = {
        "header:Authentication-Results:asText:all": [
            "mx.home.example; spf=softfail smtp.mailfrom=raid@home.example; "
            "dmarc=fail header.from=home.example policy.dmarc=reject"
        ],
        "textBody": [],
        "htmlBody": [],
        "bodyValues": {},
        "attachments": [],
    }
    own = frozenset({"home.example"})

    def codes(own_systems: bool) -> set[str]:
        found = scorer.message_findings(
            message, email, checks.Known(), {"mx.home.example"}, "US", own,
            from_own_systems=own_systems,
        )  # fmt: skip
        return {f.code for f in found}

    assert {"dmarc_fail", "forged_own_domain"} <= codes(False)
    assert not {"dmarc_fail", "forged_own_domain", "spf_fail"} & codes(True)


def test_validation() -> None:
    assert sources.network(" 10.0.0.0/8 ") == "10.0.0.0/8"
    assert sources.network("10.1.2.3/8") == "10.0.0.0/8"
    assert sources.network("203.0.113.7") == "203.0.113.7"
    assert sources.network("2001:db8::/48") == "2001:db8::/48"
    for bad in ["0.0.0.0/0", "10.0.0.0/7", "2001::/16", "127.0.0.1", "::1", "nas.lan", ""]:
        with pytest.raises(ValueError):
            sources.network(bad)
    assert sources.domain(" @Home.Example. ") == "home.example"
    for bad in ["home", "-x.example", "a b.example", "x..example"]:
        with pytest.raises(ValueError):
            sources.domain(bad)


class FakeJmap:
    """Email/get with only the headers the scorer reads."""

    def __init__(self, emails: dict[str, list[str]]) -> None:
        self.emails = emails

    async def call(self, method: str, args: dict[str, Any]) -> dict[str, Any]:
        assert method == "Email/get"
        return {
            "list": [
                {"id": i, "header:Authentication-Results:asText:all": [],
                 "header:Received:asRaw:all": self.emails[i], "htmlBody": [], "textBody": [],
                 "bodyValues": {}, "attachments": []}
                for i in args["ids"]
            ]
        }  # fmt: skip


@pytest.mark.db
async def test_saving_rescores_and_remakes_records(
    app_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ailabox.config import Settings
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, Message, MessageRecord, MessageRisk
    from ailabox.risk import scorer

    c = app_client
    r = await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    assert (await c.get("/api/v1/admin/mailserver/trusted-sources")).json() == {
        "networks": [], "domains": [], "rescoring": 0,
    }  # fmt: skip
    for bad in [{"networks": ["0.0.0.0/0"]}, {"networks": ["nas.lan"]}, {"domains": ["x"]}]:
        r = await c.put("/api/v1/admin/mailserver/trusted-sources", json=bad, headers=_csrf(c))
        assert r.status_code == 422, bad

    sessions = db_engine.session_factory()
    now = datetime.now(UTC)
    ids: dict[str, uuid.UUID] = {}
    async with sessions() as db:
        account = await db.scalar(select(Account))
        assert account is not None
        account.jmap_account_id, account.email_address = "acct", "me@home.example"
        for key, sender, age in [("raid", "raid@nas.home.example", 1),
                                 ("bank", "alerts@bank.example", 1),
                                 ("old", "raid@nas.home.example", 90)]:  # fmt: skip
            m = Message(
                id=uuid.uuid4(), account_id=account.id, jmap_id=key, thread_jmap_id=key,
                blob_id=key, mailbox_ids=["in"], subject=key, received_at=now - timedelta(days=age),
                from_=[{"name": key, "email": sender}],
                risk_pending=False, to=[], cc=[], bcc=[], reply_to=[], keywords=[],
            )  # fmt: skip
            db.add(m)
            db.add(MessageRisk(message_id=m.id, account_id=account.id, score=0, level="ok",
                               reasons=[], checks_version=1, authenticated=False))  # fmt: skip
            db.add(MessageRecord(message_id=m.id, account_id=account.id, received_at=m.received_at,
                                 status="classified", catalogue_version=2))  # fmt: skip
            ids[key] = m.id
        await db.commit()
        aid = account.id

    r = await c.put(
        "/api/v1/admin/mailserver/trusted-sources",
        json={"networks": ["10.0.0.0/8", " 10.0.0.0/8", ""], "domains": ["Home.Example"]},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["networks"] == ["10.0.0.0/8"] and out["domains"] == ["home.example"]
    assert out["rescoring"] == 2  # the last 30 days only
    again = await c.put("/api/v1/admin/mailserver/trusted-sources",
                        json={"networks": ["10.0.0.0/8"], "domains": ["home.example"]},
                        headers=_csrf(c))  # fmt: skip
    assert again.json()["rescoring"] == 0  # nothing changed

    async def hostname(jmap: Any) -> str:
        return HOST

    moves: list[tuple[str, list[str]]] = []

    async def apply_action(
        db: Any, sm: Any, jm: Any, a: Any, ja: Any, msgs: Any, action: str
    ) -> int:
        moves.append((action, [m.jmap_id for m in msgs]))
        return len(msgs)

    monkeypatch.setattr(scorer, "_server_hostname", hostname)
    monkeypatch.setattr(scorer.service, "apply_action", apply_action)
    jmap = FakeJmap({
        "raid": [received("nas", "unknown", "10.0.0.5"), received("x", "y", "10.9.9.9", "nas")],
        "bank": [received("mx.bank.example", "mx.bank.example", "198.51.100.9")],
    })  # fmt: skip
    settings = Settings(risk={"ocr_days": 0})  # type: ignore[call-arg]
    while await scorer.score_pending(jmap, sessions, settings, aid, "acct"):  # type: ignore[arg-type]
        pass
    async with sessions() as db:
        raid = await db.get(MessageRisk, ids["raid"])
        bank = await db.get(MessageRisk, ids["bank"])
        assert raid is not None and bank is not None
        assert (raid.authenticated, raid.trusted_source) == (True, "network")
        assert (bank.authenticated, bank.trusted_source) == (False, None)
        pending = {
            k: (await db.get(Message, i)).record_pending  # type: ignore[union-attr]
            for k, i in ids.items()
        }
        # Only the record whose trust changed is made again.
        assert pending == {"raid": True, "bank": False, "old": False}
    # Newly trusted network mail comes out of Junk.
    assert moves == [("out_of_junk", ["raid"])]

    # Scored again later (new checks): it was trusted already, so a message you've put
    # back in Junk yourself stays there.
    async with sessions() as db:
        await db.execute(update(Message).where(Message.id == ids["raid"]).values(risk_pending=True))
        await db.commit()
    while await scorer.score_pending(jmap, sessions, settings, aid, "acct"):  # type: ignore[arg-type]
        pass
    assert moves == [("out_of_junk", ["raid"])]
