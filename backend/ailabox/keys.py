"""The instance secret key: signs URLs (e.g. image-proxy links) and encrypts stored secrets."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox.config import Settings
from ailabox.db.models import InstanceSetting

SECRET_KEY_SETTING = "secret_key"  # noqa: S105 - a setting name
_cache: bytes | None = None


async def load_secret_key(db: AsyncSession, settings: Settings) -> bytes:
    """Return the configured key, or the stored one, creating it on first use."""
    global _cache
    configured = settings.security.secret_key.get_secret_value()
    if configured:
        _cache = configured.encode()
        return _cache
    row = await db.get(InstanceSetting, SECRET_KEY_SETTING)
    if row is None:
        row = InstanceSetting(key=SECRET_KEY_SETTING, value={"key": secrets.token_urlsafe(48)})
        db.add(row)
        await db.commit()
    _cache = str(row.value["key"]).encode()
    return _cache


def secret_key() -> bytes:
    if _cache is None:
        raise RuntimeError("Secret key not loaded")
    return _cache


def sign(*parts: str) -> str:
    mac = hmac.new(secret_key(), "\x1f".join(parts).encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:18]).decode().rstrip("=")


def verify(signature: str, *parts: str) -> bool:
    return hmac.compare_digest(sign(*parts), signature)


# --- encrypting stored secrets (e.g. an import source's password) ----------------------


def _aead() -> AESGCM:
    # The info string predates the project's name and must never change: every secret
    # already stored (import passwords, OpenPGP and S/MIME keys, the push key) depends on it.
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"neutron stored secrets v1"
    ).derive(secret_key())
    return AESGCM(key)


def encrypt(plaintext: str, context: str) -> str:
    """Encrypt with a key derived from the instance secret. ``context`` binds it to a use."""
    nonce = secrets.token_bytes(12)
    sealed = _aead().encrypt(nonce, plaintext.encode(), context.encode())
    return "v1:" + base64.urlsafe_b64encode(nonce + sealed).decode()


def decrypt(token: str, context: str) -> str:
    """Reverse ``encrypt``. Raises ValueError if the token was altered or the key changed."""
    if not token.startswith("v1:"):
        raise ValueError("Unknown secret format")
    data = base64.urlsafe_b64decode(token[3:].encode())
    try:
        return _aead().decrypt(data[:12], data[12:], context.encode()).decode()
    except InvalidTag as e:
        raise ValueError(
            "The stored secret can't be decrypted (was the secret key changed?)"
        ) from e
