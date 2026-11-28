"""End-to-end OpenPGP against Stalwart: keys, signed and encrypted sending, reading,
Autocrypt. Mail goes only between the test's own throwaway accounts in ailabox.test."""

from __future__ import annotations

import asyncio
import base64
from email.message import EmailMessage
from email.utils import make_msgid
from typing import Any

import pytest
from httpx import AsyncClient

from ailabox.jmap.client import CORE, MAIL, JmapClient
from ailabox.pgp import core
from ailabox.stalwart import ADMIN_USING, admin_account_id
from tests.test_compose_integration import PDF, _new_account
from tests.test_stalwart_integration import DOMAIN, PASSWORD, _csrf, stalwart_account

pytestmark = [pytest.mark.db, pytest.mark.stalwart]
__all__ = ["stalwart_account"]


async def _raw_mail(jmap: JmapClient, account: str, subject: str) -> tuple[bytes, dict[str, Any]]:
    for _ in range(60):
        ids = (
            await jmap.call("Email/query", {"accountId": account, "filter": {"subject": subject}})
        )["ids"]
        if ids:
            got = await jmap.call(
                "Email/get",
                {
                    "accountId": account,
                    "ids": ids[:1],
                    "properties": ["blobId", "header:Bcc", "header:Autocrypt:asText"],
                },
            )
            e = got["list"][0]
            resp = await jmap.download(account, e["blobId"])
            try:
                return await resp.aread(), e
            finally:
                await resp.aclose()
        await asyncio.sleep(0.25)
    raise AssertionError(f"no mail '{subject}' in {account}")


async def _import(jmap: JmapClient, account: str, raw: bytes) -> None:
    boxes = await jmap.call("Mailbox/get", {"accountId": account, "ids": None}, (CORE, MAIL))
    inbox = next(b["id"] for b in boxes["list"] if b.get("role") == "inbox")
    blob = await jmap.upload(account, raw, "message/rfc822")
    done = await jmap.call(
        "Email/import",
        {
            "accountId": account,
            "emails": {"m": {"blobId": blob["blobId"], "mailboxIds": {inbox: True}}},
        },
        (CORE, MAIL),
    )
    assert done.get("created"), done


async def test_openpgp(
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

    friend_id, friend = await _new_account(jmap)
    hidden_id, hidden = await _new_account(jmap)
    admin = await admin_account_id(jmap)
    friend_key = core.generate("Friend", friend)
    friend_own = core.OwnKey(friend_key, None, [friend], "")
    try:
        assert (await c.get("/api/v1/pgp/keys")).json() == {"own": [], "others": []}
        r = await c.post("/api/v1/pgp/keys/generate", json={"email": address}, headers=_csrf(c))
        assert r.status_code == 201, r.text
        mine = r.json()
        assert mine["own"] and mine["emails"] == [address] and mine["source"] == "generated"
        nope = await c.post(
            "/api/v1/pgp/keys/generate", json={"email": "x@example.com"}, headers=_csrf(c)
        )
        assert nope.status_code == 422

        # Someone else's public key; their secret key is refused as mine.
        friend_pub = core.armor_public(core.public_part(friend_key))
        r = await c.post("/api/v1/pgp/keys/import", json={"key": friend_pub}, headers=_csrf(c))
        assert r.status_code == 200 and r.json()[0]["emails"] == [friend]
        stolen = await c.post(
            "/api/v1/pgp/keys/import", json={"key": core.armor_secret(friend_key)}, headers=_csrf(c)
        )
        assert stolen.status_code == 422
        known = (await c.get("/api/v1/pgp/recipients", params={"email": [friend, hidden]})).json()
        assert [(k["email"], bool(k["fingerprint"])) for k in known] == [
            (friend, True),
            (hidden, False),
        ]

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
            "html": "<p>Secret plan, invented.</p>",
            "attachments": [
                {
                    "blob_id": pdf["blob_id"],
                    "name": "plan.pdf",
                    "type": "application/pdf",
                    "cid": None,
                }
            ],
        }

        # Encrypting needs a key for every recipient.
        bad = await c.post(
            "/api/v1/send",
            json={**base, "subject": "x", "encrypt": True, "bcc": [{"email": hidden}]},
            headers=_csrf(c),
        )
        assert bad.status_code == 422 and hidden in bad.json()["detail"]

        # Signed and encrypted, with a Bcc that must not leak.
        hidden_key = core.generate("Hidden", hidden)
        await c.post(
            "/api/v1/pgp/keys/import",
            json={"key": core.armor_public(core.public_part(hidden_key))},
            headers=_csrf(c),
        )
        r = await c.post(
            "/api/v1/send",
            json={
                **base,
                "subject": "Sealed",
                "encrypt": True,
                "sign": True,
                "bcc": [{"email": hidden}],
            },
            headers=_csrf(c),
        )
        assert r.status_code == 200, r.text
        sent_id = r.json()["message_id"]
        raw, meta = await _raw_mail(jmap, friend_id, "Sealed")
        assert b"multipart/encrypted" in raw and b"Secret plan" not in raw
        assert meta["header:Bcc"] is None
        assert meta["header:Autocrypt:asText"] and f"addr={address}" in meta[
            "header:Autocrypt:asText"
        ].replace(" ", "")
        friend_ring = core.Keyring(own=[friend_own])
        my_cert = core.read_public(
            (await c.get(f"/api/v1/pgp/keys/{mine['fingerprint']}/public")).content
        )[0]
        friend_ring.add_cert(my_cert)
        opened = core.unwrap(raw, friend_ring)
        assert opened is not None and opened.entity is not None
        assert opened.signature and opened.signature.status == "verified"
        rendered = core.render_entity(opened.entity)
        assert "Secret plan" in (rendered.html or "")
        assert [p.name for p in rendered.parts] == ["plan.pdf"]
        hidden_raw, _ = await _raw_mail(jmap, hidden_id, "Sealed")
        hidden_ring = core.Keyring(own=[core.OwnKey(hidden_key, None, [hidden], "")])
        assert core.unwrap(hidden_raw, hidden_ring).entity is not None  # type: ignore[union-attr]

        # My Sent copy reads back in Ailabox, attachment included.
        await sync.sync()
        detail = (await c.get(f"/api/v1/messages/{sent_id}")).json()
        assert detail["security"]["encrypted"] and "Secret plan" in detail["html"]
        assert detail["security"]["signature"]["status"] == "verified"
        assert detail["security"]["signature"]["matches_sender"]
        (att,) = detail["attachments"]
        assert att["name"] == "plan.pdf" and "/decrypted/" in att["url"]
        got = await c.get(att["download_url"])
        assert got.status_code == 200 and got.content == PDF

        # Signed only.
        r = await c.post(
            "/api/v1/send", json={**base, "subject": "Signed only", "sign": True}, headers=_csrf(c)
        )
        assert r.status_code == 200, r.text
        raw, _ = await _raw_mail(jmap, friend_id, "Signed only")
        assert b"multipart/signed" in raw and b"Secret plan" in raw
        checked = core.unwrap(raw, friend_ring)
        assert checked is not None and checked.signature and checked.signature.status == "verified"

        # Mail to me: encrypted and signed by my friend, with an Autocrypt header.
        msg = EmailMessage()
        msg["From"] = friend
        msg["To"] = address
        msg["Subject"] = "From a friend"
        msg["Message-ID"] = make_msgid(domain=DOMAIN)
        msg["Autocrypt"] = core.autocrypt_header(friend, core.public_part(friend_key)).replace(
            "\r\n", ""
        )
        msg.set_content("Invented reply.")
        sealed = core.protect(msg.as_bytes(), friend_own, [my_cert])
        await _import(jmap, jmap_account, sealed)
        await sync.sync()
        async with sessions() as db:
            row = (
                await db.execute(
                    Message.__table__.select().where(Message.subject == "From a friend")
                )
            ).first()
        assert row is not None
        detail = (await c.get(f"/api/v1/messages/{row.id}")).json()
        assert detail["security"]["encrypted"] and "Invented reply." in detail["html"]
        assert detail["security"]["signature"]["status"] == "verified"
        assert not any(
            a["name"] in ("encrypted.asc", "signature.asc") for a in detail["attachments"]
        )

        # A new sender's Autocrypt key is learned from arriving mail.
        stranger_key = core.generate("Stranger", f"stranger@{DOMAIN}")
        note = EmailMessage()
        note["From"] = f"stranger@{DOMAIN}"
        note["To"] = address
        note["Subject"] = "Hello with a key"
        note["Message-ID"] = make_msgid(domain=DOMAIN)
        keydata = base64.b64encode(bytes(core.public_part(stranger_key))).decode()
        note["Autocrypt"] = f"addr=stranger@{DOMAIN}; prefer-encrypt=mutual; keydata={keydata}"
        note.set_content("Plain hello.")
        await _import(jmap, jmap_account, note.as_bytes())
        await sync.sync()
        others = (await c.get("/api/v1/pgp/keys")).json()["others"]
        learned = [k for k in others if f"stranger@{DOMAIN}" in k["emails"]]
        assert learned and learned[0]["source"] == "autocrypt" and learned[0]["prefer_encrypt"]

        # Without the signer's key, a signature is "unknown", not an error.
        friend_fpr = core.key_info(core.public_part(friend_key)).fingerprint
        assert (
            await c.delete(f"/api/v1/pgp/keys/{friend_fpr}", headers=_csrf(c))
        ).status_code == 204
        detail = (await c.get(f"/api/v1/messages/{row.id}")).json()
        assert detail["security"]["signature"]["status"] == "unknown"
        assert "Invented reply." in detail["html"]

        # Exporting my secret key needs my password.
        wrong = await c.post(
            f"/api/v1/pgp/keys/{mine['fingerprint']}/secret",
            json={"password": "not it"},
            headers=_csrf(c),
        )
        assert wrong.status_code == 403
        ok = await c.post(
            f"/api/v1/pgp/keys/{mine['fingerprint']}/secret",
            json={"password": PASSWORD},
            headers=_csrf(c),
        )
        assert ok.status_code == 200 and b"PRIVATE KEY BLOCK" in ok.content

        settings = await c.put(
            "/api/v1/pgp/settings",
            json={"sign_by_default": True, "autocrypt": False},
            headers=_csrf(c),
        )
        assert settings.json() == {"sign_by_default": True, "autocrypt": False}
    finally:
        await jmap.call(
            "x:Account/set", {"accountId": admin, "destroy": [friend_id, hidden_id]}, ADMIN_USING
        )
