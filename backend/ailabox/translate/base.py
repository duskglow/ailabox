"""What every translation engine provides, and text handling they share."""

from __future__ import annotations

import re
from typing import Protocol

MAX_CHARS = 20_000  # of a message's text translated at most
MAX_SENTENCE_CHARS = 600

# Names for the languages people meet most; others fall back to the pack index's names.
NAMES = {
    "ar": "Arabic", "az": "Azerbaijani", "bg": "Bulgarian", "bn": "Bengali",
    "ca": "Catalan", "cs": "Czech", "da": "Danish", "de": "German", "el": "Greek",
    "en": "English", "eo": "Esperanto", "es": "Spanish", "et": "Estonian", "eu": "Basque",
    "fa": "Persian", "fi": "Finnish", "fr": "French", "ga": "Irish", "gl": "Galician",
    "he": "Hebrew", "hi": "Hindi", "hu": "Hungarian", "id": "Indonesian", "it": "Italian",
    "ja": "Japanese", "ko": "Korean", "ky": "Kyrgyz", "lt": "Lithuanian", "lv": "Latvian",
    "ms": "Malay", "nb": "Norwegian", "nl": "Dutch", "pl": "Polish", "pt": "Portuguese",
    "ro": "Romanian", "ru": "Russian", "sk": "Slovak", "sl": "Slovenian", "sq": "Albanian",
    "sv": "Swedish", "sw": "Swahili", "th": "Thai", "tl": "Tagalog", "tr": "Turkish",
    "uk": "Ukrainian", "ur": "Urdu", "vi": "Vietnamese", "zh": "Chinese",
}  # fmt: skip


def name(code: str | None) -> str:
    return NAMES.get(code or "", code or "an unknown language")


class TranslateError(Exception):
    """A translation failed. ``retryable``: the engine was unavailable, not the request."""

    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class Translator(Protocol):
    engine: str

    async def translate(self, text: str, source: str, target: str) -> str: ...


_SENTENCE_END = re.compile("(?<=[.!?。！？])\\s+")  # noqa: RUF001 - CJK stops


def pieces(text: str) -> list[list[str]]:
    """Text as lines of sentences, so a translation keeps the line structure.

    Each line becomes a list of sentences (empty for blank lines); very long sentences
    are cut, since translation models handle a sentence at a time.
    """
    out: list[list[str]] = []
    for line in text[:MAX_CHARS].splitlines():
        line = line.strip()
        if not line:
            out.append([])
            continue
        sentences: list[str] = []
        for s in _SENTENCE_END.split(line):
            while len(s) > MAX_SENTENCE_CHARS:
                cut = s.rfind(" ", 0, MAX_SENTENCE_CHARS)
                cut = cut if cut > MAX_SENTENCE_CHARS // 2 else MAX_SENTENCE_CHARS
                sentences.append(s[:cut].strip())
                s = s[cut:].strip()
            if s:
                sentences.append(s)
        out.append(sentences)
    # Collapse runs of blank lines.
    tidy: list[list[str]] = []
    for line_ in out:
        if not line_ and tidy and not tidy[-1]:
            continue
        tidy.append(line_)
    return tidy


def join(lines: list[list[str]]) -> str:
    return "\n".join(" ".join(s for s in line if s) for line in lines).strip()
