"""The instance secret key, used to sign URLs (e.g. image-proxy links)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from sqlalchemy.ext.asyncio import AsyncSession

from neutron.config import Settings
from neutron.db.models import InstanceSetting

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
