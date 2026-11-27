"""Web Push: VAPID tokens, payload encryption a browser can read, notification text."""

from __future__ import annotations

import base64
import json
import os
import uuid
from datetime import UTC, datetime

import http_ece  # type: ignore[import-untyped]
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from neutron.db.models import Message
from neutron.push import notify, webpush


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def test_vapid_token_verifies() -> None:
    vapid = webpush.Vapid(ec.generate_private_key(ec.SECP256R1()))
    header = vapid.authorization("https://push.example.net/send/abc123", "https://mail.example.com")
    assert header.startswith("vapid t=") and f", k={vapid.public_key}" in header
    token = header[len("vapid t=") : header.index(",")]
    head, claims, sig = token.split(".")
    payload = json.loads(_unb64u(claims))
    assert payload["aud"] == "https://push.example.net"
    assert payload["sub"] == "https://mail.example.com" and payload["exp"] > 0
    raw = _unb64u(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), _unb64u(vapid.public_key))
    public.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))  # raises if bad


def test_payload_decrypts_in_the_browser() -> None:
    browser = ec.generate_private_key(ec.SECP256R1())
    p256dh = _b64u(
        browser.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
    )
    auth = _b64u(os.urandom(16))
    sealed = webpush.encrypt(b'{"title":"Hi"}', p256dh, auth)
    plain = http_ece.decrypt(
        sealed, private_key=browser, auth_secret=_unb64u(auth), version="aes128gcm"
    )
    assert plain == b'{"title":"Hi"}'


def _message(sender: str, subject: str) -> Message:
    return Message(
        id=uuid.uuid4(),
        thread_jmap_id="t" + str(len(subject)),
        subject=subject,
        from_=[{"name": sender, "email": f"{sender.lower()}@example.com"}],
        received_at=datetime.now(UTC),
    )


def test_notification_text() -> None:
    one = notify.build([_message("Ann", "Lunch?")], unread=3, details=True)
    assert one == {"title": "Ann", "body": "Lunch?", "unread": 3, "thread": "t6"}
    many = notify.build([_message("Ann", "a"), _message("Bo", "b"), _message("Ann", "c")], 5, True)
    assert many["title"] == "3 new messages" and many["body"] == "Ann, Bo" and "thread" not in many
    private = notify.build([_message("Ann", "Secret")], unread=1, details=False)
    assert private["title"] == "New mail" and "Secret" not in json.dumps(private)
