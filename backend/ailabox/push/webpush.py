"""Web Push (RFC 8030, 8291, 8292): notifications to browsers and installed apps.

The instance has one VAPID key pair, made on first use and kept in the database with
the private key encrypted (ailabox.keys). Each notification is encrypted to the
subscribing browser's key (aes128gcm), so the push service in between (Google, Mozilla,
Apple) can't read it, and is signed with the VAPID key so only this server can send to
those subscriptions.
"""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import http_ece  # type: ignore[import-untyped]
import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox import keys
from ailabox.db.models import InstanceSetting
from ailabox.mail.proxy import ProxyError, _check_host

VAPID_SETTING = "vapid"
VAPID_CONTEXT = "vapid-private-key"
TIMEOUT = httpx.Timeout(15.0)
MAX_PAYLOAD = 3000  # push services accept about 4 kB; stay well under after encryption


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass
class Vapid:
    private_key: ec.EllipticCurvePrivateKey

    @property
    def public_key(self) -> str:
        """The application server key browsers subscribe with (uncompressed P-256 point)."""
        raw = self.private_key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        return _b64u(raw)

    def authorization(self, endpoint: str, subject: str) -> str:
        """The VAPID Authorization header for one push service (RFC 8292)."""
        parts = urlsplit(endpoint)
        header = {"typ": "JWT", "alg": "ES256"}
        claims = {
            "aud": f"{parts.scheme}://{parts.netloc}",
            "exp": int(time.time()) + 12 * 3600,
            "sub": subject,
        }
        signing_input = (
            _b64u(json.dumps(header, separators=(",", ":")).encode())
            + "."
            + _b64u(json.dumps(claims, separators=(",", ":")).encode())
        )
        der = self.private_key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        token = signing_input + "." + _b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
        return f"vapid t={token}, k={self.public_key}"


async def load_vapid(db: AsyncSession) -> Vapid:
    """The instance's VAPID key pair, created on first use."""
    row = await db.get(InstanceSetting, VAPID_SETTING)
    if row is not None:
        pem = keys.decrypt(str(row.value["private"]), VAPID_CONTEXT)
        key = serialization.load_pem_private_key(pem.encode(), password=None)
        assert isinstance(key, ec.EllipticCurvePrivateKey)
        return Vapid(key)
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    db.add(InstanceSetting(key=VAPID_SETTING, value={"private": keys.encrypt(pem, VAPID_CONTEXT)}))
    await db.commit()
    return Vapid(key)


def encrypt(payload: bytes, p256dh: str, auth: str) -> bytes:
    """Encrypt a payload to a subscription's keys (RFC 8291, aes128gcm)."""
    server_key = ec.generate_private_key(ec.SECP256R1())
    sealed: bytes = http_ece.encrypt(
        payload,
        private_key=server_key,
        dh=_unb64u(p256dh),
        auth_secret=_unb64u(auth),
        version="aes128gcm",
    )
    return sealed


class PushGone(Exception):
    """The subscription no longer exists (the browser unsubscribed or the app was removed)."""


async def send(
    vapid: Vapid,
    subject: str,
    endpoint: str,
    p256dh: str,
    auth: str,
    message: dict[str, Any],
    *,
    ttl: int = 24 * 3600,
    urgency: str = "normal",
    client: httpx.AsyncClient | None = None,
) -> None:
    """Send one notification. Raises PushGone if the subscription has expired."""
    if not endpoint.startswith("https://"):
        raise ProxyError("push endpoints must use https")
    await _check_host(endpoint)
    body = json.dumps(message, separators=(",", ":")).encode()
    if len(body) > MAX_PAYLOAD:
        raise ValueError("notification too large")
    own = client is None
    http = client or httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
    try:
        resp = await http.post(
            endpoint,
            content=encrypt(body, p256dh, auth),
            headers={
                "Authorization": vapid.authorization(endpoint, subject),
                "Content-Encoding": "aes128gcm",
                "Content-Type": "application/octet-stream",
                "TTL": str(ttl),
                "Urgency": urgency,
            },
        )
    finally:
        if own:
            await http.aclose()
    if resp.status_code in (404, 410):
        raise PushGone(endpoint)
    resp.raise_for_status()
