"""Reading the text in pictures, for the scam checks.

Some scams put everything in an attached picture ("INVOICE.jpg" showing a fake PayPal
invoice and a number to call) so that checks on the text find nothing. Tesseract reads
the picture, and the text goes through the same checks, and to the language model.

Pictures are hostile input. Tesseract runs as a separate program with a time limit, on
pictures of bounded size, and only for recent mail that has almost no text of its own:
not for every logo in every newsletter, nor for years of imported mail.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
from typing import Any

from ailabox.jmap.client import JmapClient, JmapError
from ailabox.risk.checks import IMAGE_TYPES

log = logging.getLogger(__name__)

MAX_IMAGES = 3
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MIN_IMAGE_BYTES = 2 * 1024  # smaller is a spacer or an icon
MAX_TEXT = 20_000
TIMEOUT = 30.0
# A message with more of its own text than this is read the normal way.
MAX_OWN_TEXT = 500


def available() -> bool:
    return shutil.which("tesseract") is not None


def wanted(own_text: str, attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The pictures worth reading: attachments of a message with little text of its own."""
    if len(" ".join(own_text.split())) > MAX_OWN_TEXT:
        return []
    out = []
    for a in attachments[:50]:
        kind = str(a.get("type") or "").lower()
        size = int(a.get("size") or 0)
        if kind in IMAGE_TYPES and MIN_IMAGE_BYTES <= size <= MAX_IMAGE_BYTES and a.get("blobId"):
            out.append(a)
    return out[:MAX_IMAGES]


async def read_image(data: bytes, languages: str) -> str:
    """The text Tesseract finds in one picture; empty if it can't read it."""
    proc = await asyncio.create_subprocess_exec(
        "tesseract", "stdin", "stdout", "-l", languages, "--psm", "3",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    try:
        out, _ = await asyncio.wait_for(proc.communicate(data), TIMEOUT)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        log.info("Reading a picture took too long; skipped")
        return ""
    if proc.returncode != 0:
        return ""
    return out.decode("utf-8", "replace")[:MAX_TEXT]


async def _download(jmap: JmapClient, account: str, blob_id: str) -> bytes | None:
    try:
        resp = await jmap.download(account, blob_id)
    except (JmapError, OSError):
        return None
    try:
        data = bytearray()
        async for chunk in resp.aiter_bytes():
            data += chunk
            if len(data) > MAX_IMAGE_BYTES:
                return None
        return bytes(data)
    finally:
        await resp.aclose()


async def text_in_pictures(
    jmap: JmapClient, account: str, pictures: list[dict[str, Any]], languages: str
) -> str:
    """The text in a message's pictures, joined; empty if there is none or OCR is off."""
    if not pictures or not languages or not available():
        return ""
    parts = []
    for a in pictures:
        data = await _download(jmap, account, str(a["blobId"]))
        if data:
            try:
                found = await read_image(data, languages)
            except OSError:
                log.warning("Couldn't run tesseract", exc_info=True)
                return ""
            if found.strip():
                parts.append(" ".join(found.split()))
    return "\n".join(parts)[:MAX_TEXT]
