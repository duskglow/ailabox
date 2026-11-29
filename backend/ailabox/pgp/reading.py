"""Showing signed and encrypted messages, OpenPGP and S/MIME alike.

The mail server sees an encrypted message as one opaque part, so for those Ailabox
downloads the raw message, decrypts it with the account's keys and renders the inside
here, through the same HTML sanitiser as any other mail. Decrypted attachments are
served by decrypting again on request (``decrypted_part``); nothing decrypted is
stored. Signed messages are shown as usual, with the signature checked.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from email import message_from_bytes
from typing import Literal
from urllib.parse import quote

from ailabox import isolate
from ailabox.db.models import Message
from ailabox.jmap.client import JmapClient
from ailabox.mail.html import sanitize, text_to_html
from ailabox.mail.service import Attachment, MessageBody, proxy_url
from ailabox.pgp import core
from ailabox.smime import core as smime

# The PGP/MIME and S/MIME plumbing isn't for the reader.
PLUMBING = {
    "application/pgp-encrypted",
    "application/pgp-signature",
    *smime.SIGNATURE_TYPES,
    *smime.MIME_TYPES,
}
MAX_RAW = 50 * 1024 * 1024


@dataclass
class Security:
    encrypted: bool
    signature: core.Signature | None
    error: str | None
    method: Literal["openpgp", "smime"] = "openpgp"
    signer_cert: bytes | None = None  # S/MIME: the signer's certificate, to remember


@dataclass
class Keys:
    """Loaders for the account's OpenPGP keyring and S/MIME certificates."""

    openpgp: Callable[[], Awaitable[core.Keyring]]
    smime: Callable[[], Awaitable[smime.CertStore]]


async def unwrap(raw: bytes, keys: Keys) -> core.Unwrapped | None:
    if smime.is_smime(message_from_bytes(raw)):
        return smime.unwrap(raw, await keys.smime())
    ring = await keys.openpgp()
    try:
        # In a separate process with a memory cap: a message can decompress to gigabytes.
        return await isolate.run(core.unwrap_with_spec, raw, ring.spec)
    except isolate.IsolatedError as e:
        return core.Unwrapped(
            encrypted=True, error=f"This message couldn't be opened safely ({e})."
        )


@dataclass
class DecryptedPart:
    index: int
    name: str
    type: str
    size: int
    inline: bool


def decrypted_url(message_id: uuid.UUID, index: int, name: str, download: bool = False) -> str:
    url = f"/api/v1/messages/{message_id}/decrypted/{index}?name={quote(name)}"
    return url + ("&download=1" if download else "")


async def raw_message(jmap: JmapClient, message: Message, jmap_account_id: str) -> bytes:
    resp = await jmap.download(jmap_account_id, message.blob_id, "message.eml", "message/rfc822")
    try:
        data = bytearray()
        async for chunk in resp.aiter_bytes():
            data.extend(chunk)
            if len(data) > MAX_RAW:
                raise core.PgpError("The message is too large to decrypt here.")
        return bytes(data)
    finally:
        await resp.aclose()


async def apply(
    body: MessageBody,
    jmap: JmapClient,
    message: Message,
    jmap_account_id: str,
    keys: Keys,
    load_remote: bool,
) -> tuple[MessageBody, Security | None, list[DecryptedPart]]:
    """Decrypt or verify a message whose body looked protected."""
    try:
        raw = await raw_message(jmap, message, jmap_account_id)
        result = await unwrap(raw, keys)
    except (core.PgpError, smime.SmimeError) as e:
        return body, Security(encrypted=True, signature=None, error=str(e)), []
    if result is None:
        return body, None, []
    security = Security(
        result.encrypted, result.signature, result.error, result.method, result.signer_cert
    )
    body.attachments = [
        a
        for a in body.attachments
        if a.type.lower() not in PLUMBING
        and not (result.encrypted and a.name in ("encrypted.asc", "smime.p7m"))
        and a.name != "smime.p7s"
    ]
    if result.text is not None:
        body.html = text_to_html(result.text)
        body.has_html = False
        body.remote_images = 0
        return body, security, []
    if result.entity is None:
        if result.encrypted:
            body.html = ""
            body.remote_images = 0
        return body, security, []
    rendered = core.render_entity(result.entity)
    by_cid = {p.cid: p for p in rendered.parts if p.cid}

    def cid_url(cid: str) -> str | None:
        p = by_cid.get(cid)
        return decrypted_url(message.id, p.index, p.name) if p else None

    proxy = (lambda u: proxy_url(message.account_id, u)) if load_remote else None
    source = rendered.html if rendered.html is not None else text_to_html(rendered.text or "")
    clean = await asyncio.to_thread(sanitize, source, cid_url, proxy)
    referenced = set(re.findall(r"cid:([^\"')\s]+)", rendered.html or ""))
    body.html = clean.html
    body.has_html = rendered.html is not None
    body.remote_images = clean.remote_images
    body.attachments = []
    parts = [
        DecryptedPart(p.index, p.name, p.type, p.size, p.inline)
        for p in rendered.parts
        if not (p.cid and p.cid in referenced)
    ]
    return body, security, parts


async def decrypted_part(
    jmap: JmapClient,
    message: Message,
    jmap_account_id: str,
    keys: Keys,
    index: int,
) -> tuple[bytes, str, str]:
    raw = await raw_message(jmap, message, jmap_account_id)
    result = await unwrap(raw, keys)
    if result is None or result.entity is None:
        raise core.PgpError(result.error if result and result.error else "Nothing to decrypt.")
    return core.entity_part(result.entity, index)


__all__ = ["Attachment", "DecryptedPart", "Keys", "Security", "apply", "decrypted_part"]
