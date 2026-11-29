"""End-to-end S/MIME against Stalwart with an invented CA. Mail goes only between the
test's own throwaway accounts in ailabox.test."""

from __future__ import annotations

from email.message import EmailMessage
from email.utils import make_msgid

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs12
from httpx import AsyncClient

from ailabox.jmap.client import JmapClient
from ailabox.smime import core
from ailabox.stalwart import ADMIN_USING, admin_account_id
from tests.test_compose_integration import PDF, _new_account
from tests.test_pgp_integration import _import, _raw_mail
from tests.test_smime_unit import _ca, _leaf, _store
from tests.test_stalwart_integration import DOMAIN, PASSWORD, _csrf, stalwart_account

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]


async def test_smime(
    app_client: AsyncClient, stalwart_account: tuple[JmapClient, str, str]
) -> None:
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, Message
    from ailabox.sync.engine import AccountSync

    jmap, jmap_account, address = stalwart_account
    c = app_client
    await c.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert (
        await c.post("/api/v1/mailbox", json={"address": address}, headers=_csrf(c))
    ).status_code == 200
    sessions = db_engine.session_factory()
    async with sessions() as db:
        account = (await db.execute(Account.__table__.select())).first()
        assert account is not None
    sync = AccountSync(jmap, sessions, account.id, jmap_account)
    await sync.sync()

    ca = _ca()
    me = _leaf(ca, address)
    friend_id, friend = await _new_account(jmap)
    friend_own = _leaf(ca, friend)
    admin = await admin_account_id(jmap)
    try:
        assert (await c.get("/api/v1/smime/certs")).json() == {"own": [], "others": []}
        p12 = pkcs12.serialize_key_and_certificates(
            b"me",
            me.key,
            me.cert,
            me.chain,
            serialization.BestAvailableEncryption(b"invented-pass"),
        )
        wrong = await c.post(
            "/api/v1/smime/certs/import",
            files={"file": ("me.p12", p12)},
            data={"password": "nope"},
            headers=_csrf(c),
        )
        assert wrong.status_code == 422
        r = await c.post(
            "/api/v1/smime/certs/import",
            files={"file": ("me.p12", p12)},
            data={"password": "invented-pass"},
            headers=_csrf(c),
        )
        assert r.status_code == 200, r.text
        mine = r.json()[0]
        assert mine["own"] and mine["emails"] == [address] and mine["issuer"] == "Invented Test CA"
        # Someone else's .p12 isn't mine.
        other_p12 = pkcs12.serialize_key_and_certificates(
            b"f", friend_own.key, friend_own.cert, None, serialization.NoEncryption()
        )
        r = await c.post(
            "/api/v1/smime/certs/import", files={"file": ("f.p12", other_p12)}, headers=_csrf(c)
        )
        assert r.status_code == 422

        identity = next(
            i for i in (await c.get("/api/v1/identities")).json() if i["email"] == address
        )
        pdf = (
            await c.post(
                "/api/v1/uploads",
                files={"file": ("plan.pdf", PDF, "application/pdf")},
                headers=_csrf(c),
            )
        ).json()
        base = {
            "identity_id": identity["id"],
            "to": [{"email": friend}],
            "html": "<p>S/MIME plan, invented.</p>",
            "method": "smime",
            "attachments": [
                {
                    "blob_id": pdf["blob_id"],
                    "name": "plan.pdf",
                    "type": "application/pdf",
                    "cid": None,
                }
            ],
        }

        # Signed: the friend checks it with the CA.
        r = await c.post(
            "/api/v1/send", json={**base, "subject": "SMIME signed", "sign": True}, headers=_csrf(c)
        )
        assert r.status_code == 200, r.text
        raw, _ = await _raw_mail(jmap, friend_id, "SMIME signed")
        friend_store = _store(friend_own, ca[1])
        got = core.unwrap(raw, friend_store)
        assert got is not None and got.signature and got.signature.status == "verified"

        # Encrypting needs the friend's certificate: they send me signed mail first.
        nope = await c.post(
            "/api/v1/send", json={**base, "subject": "x", "encrypt": True}, headers=_csrf(c)
        )
        assert nope.status_code == 422 and friend in nope.json()["detail"]
        note = EmailMessage()
        note["From"] = friend
        note["To"] = address
        note["Subject"] = "Signed by my friend"
        note["Message-ID"] = make_msgid(domain=DOMAIN)
        note.set_content("Invented, signed.")
        await _import(jmap, jmap_account, core.protect(note.as_bytes(), friend_own, []))
        await sync.sync()
        async with sessions() as db:
            row = (
                await db.execute(
                    Message.__table__.select().where(Message.subject == "Signed by my friend")
                )
            ).first()
        assert row is not None
        detail = (await c.get(f"/api/v1/messages/{row.id}")).json()
        sec = detail["security"]
        assert sec["method"] == "smime" and not sec["encrypted"]
        # The invented CA isn't one anyone trusts, so the certificate can't be vouched for.
        # An untrusted certificate can list any address: it doesn't count as the sender's,
        # and isn't kept for encrypting to them.
        assert sec["signature"]["status"] == "unknown"
        assert not sec["signature"]["matches_sender"]
        assert sec["signature"]["issuer"] == "Invented Test CA"
        assert not any(a["name"] == "smime.p7s" for a in detail["attachments"])
        assert (await c.get("/api/v1/smime/certs")).json()["others"] == []
        # Trusting the CA (importing its certificate) makes it verified.
        r = await c.post(
            "/api/v1/smime/certs/import",
            files={"file": ("ca.pem", core.pem(ca[1]).encode())},
            headers=_csrf(c),
        )
        assert r.status_code == 200, r.text
        detail = (await c.get(f"/api/v1/messages/{row.id}")).json()
        assert detail["security"]["signature"]["status"] == "verified"
        assert detail["security"]["signature"]["matches_sender"]
        # Trusted now, so the sender's certificate is kept, for their address only.
        others = (await c.get("/api/v1/smime/certs")).json()["others"]
        assert ([friend], "message", False) in [
            (o["emails"], o["source"], o["trusted"]) for o in others
        ]

        # Now encrypted and signed.
        r = await c.post(
            "/api/v1/send",
            json={**base, "subject": "SMIME sealed", "encrypt": True, "sign": True},
            headers=_csrf(c),
        )
        assert r.status_code == 200, r.text
        sent_id = r.json()["message_id"]
        raw, _ = await _raw_mail(jmap, friend_id, "SMIME sealed")
        assert b"enveloped-data" in raw and b"S/MIME plan" not in raw
        opened = core.unwrap(raw, friend_store)
        assert opened is not None and opened.entity is not None
        assert opened.signature and opened.signature.status == "verified"
        await sync.sync()
        detail = (await c.get(f"/api/v1/messages/{sent_id}")).json()
        assert detail["security"]["method"] == "smime" and detail["security"]["encrypted"]
        assert "S/MIME plan" in detail["html"]
        (att,) = detail["attachments"]
        got_pdf = await c.get(att["download_url"])
        assert got_pdf.status_code == 200 and got_pdf.content == PDF

        recips = (await c.get("/api/v1/smime/recipients", params={"email": [friend]})).json()
        assert recips[0]["fingerprint"]
        cert = await c.get(f"/api/v1/smime/certs/{mine['fingerprint']}")
        assert b"BEGIN CERTIFICATE" in cert.content
        assert (
            await c.delete(f"/api/v1/smime/certs/{mine['fingerprint']}", headers=_csrf(c))
        ).status_code == 204
        detail = (await c.get(f"/api/v1/messages/{sent_id}")).json()
        assert detail["security"]["error"]
    finally:
        await jmap.call("x:Account/set", {"accountId": admin, "destroy": [friend_id]}, ADMIN_USING)
