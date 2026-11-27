"""Byte-exact MIME handling for signed and encrypted mail (OpenPGP and S/MIME).

Signatures cover exact bytes, so these helpers work on the raw message rather than a
parsed and re-serialised one.
"""

from __future__ import annotations

import re
import secrets

CONTENT_HEADERS = {
    "content-type",
    "content-transfer-encoding",
    "content-disposition",
    "content-id",
    "content-description",
    "content-language",
}


def canonical(data: bytes) -> bytes:
    """CRLF line endings throughout."""
    return re.sub(rb"(?<!\r)\n", b"\r\n", data)


def split_headers(raw: bytes) -> tuple[list[bytes], bytes]:
    """Header fields (each with its folded continuation lines) and the body."""
    raw = canonical(raw)
    head, sep, body = raw.partition(b"\r\n\r\n")
    if not sep:
        raise ValueError("The message has no body.")
    fields: list[bytes] = []
    for line in head.split(b"\r\n"):
        if line[:1] in (b" ", b"\t") and fields:
            fields[-1] += b"\r\n" + line
        else:
            fields.append(line)
    return fields, body


def header_name(field: bytes) -> str:
    return field.split(b":", 1)[0].strip().decode("ascii", "replace").lower()


def split_entity(raw: bytes) -> tuple[list[bytes], bytes]:
    """A message's outer header fields, and its body as a MIME entity of its own.

    The entity carries the content headers (Content-Type and the like) and ends
    without a trailing line break: the CRLF before a boundary belongs to the boundary
    (RFC 2046 5.1.1), so these are exactly the bytes that get signed or encrypted.
    """
    fields, body = split_headers(raw)
    outer = [
        f
        for f in fields
        if header_name(f) not in CONTENT_HEADERS and header_name(f) != "mime-version"
    ]
    content = [f for f in fields if header_name(f) in CONTENT_HEADERS]
    if not any(header_name(f) == "content-type" for f in content):
        content.insert(0, b"Content-Type: text/plain; charset=us-ascii")
    inner = (b"\r\n".join(content) + b"\r\n\r\n" + body).rstrip(b"\r\n")
    return outer, inner


def first_part_bytes(raw: bytes, boundary: str) -> bytes | None:
    """The exact bytes of the first body part of a multipart (what was signed)."""
    raw = canonical(raw)
    delim = b"--" + boundary.encode()
    start = raw.find(delim + b"\r\n")
    if start < 0:
        return None
    start += len(delim) + 2
    end = raw.find(b"\r\n" + delim, start)
    return raw[start:end] if end >= 0 else None


def new_boundary() -> str:
    return "neutron-" + secrets.token_hex(12)


def multipart(
    outer: list[bytes], content_type: bytes, boundary: str, parts: list[bytes], preamble: bytes
) -> bytes:
    """A message with these outer headers and a multipart body of exactly these parts."""
    delim = f"--{boundary}".encode()
    out = b"\r\n".join([*outer, b"MIME-Version: 1.0", content_type]) + b"\r\n\r\n" + preamble
    for p in parts:
        out += delim + b"\r\n" + p + b"\r\n"
    return out + delim + b"--\r\n"


def single(outer: list[bytes], headers: list[bytes], body: bytes) -> bytes:
    """A message with these outer headers and a single-part body."""
    return b"\r\n".join([*outer, b"MIME-Version: 1.0", *headers]) + b"\r\n\r\n" + body
