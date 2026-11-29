"""Making untrusted text (anything from a message) safe to store.

Mail is hostile input. PostgreSQL refuses NUL characters in text and JSON, the database
driver can't encode unpaired surrogates, and indexes have size limits. A single message
with any of these must not stop the processing of every other message.
"""

from __future__ import annotations

from typing import Any

MAX_TEXT = 2000


def clean(value: Any, limit: int = MAX_TEXT) -> str:
    """Text without NUL characters or unpaired surrogates, at most ``limit`` characters."""
    text_: str = value if isinstance(value, str) else ("" if value is None else str(value))
    text_ = text_.replace("\x00", "")
    text_ = text_.encode("utf-8", "replace").decode("utf-8")
    return text_[:limit]


def clean_bytes(value: Any, limit: int) -> str:
    """Like ``clean``, but at most ``limit`` bytes in UTF-8, for values that are indexed
    (a B-tree index entry must fit in a fraction of a page)."""
    text_ = clean(value, limit)
    raw = text_.encode("utf-8")
    if len(raw) <= limit:
        return text_
    return raw[:limit].decode("utf-8", "ignore")


def scrub(value: Any, limit: int = 100_000) -> Any:
    """A JSON value with every string cleaned (dict keys too), for storing as JSONB."""
    if isinstance(value, str):
        return clean(value, limit)
    if isinstance(value, list):
        return [scrub(v, limit) for v in value]
    if isinstance(value, dict):
        return {clean(k, 1000): scrub(v, limit) for k, v in value.items()}
    return value
