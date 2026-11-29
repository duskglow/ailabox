"""Which language a message is written in (py3langid: small, offline, ~100 languages)."""

from __future__ import annotations

import re
import threading
from typing import Any

MIN_LETTERS = 20  # shorter texts aren't judged
SAMPLE_CHARS = 3000
MIN_PROBABILITY = 0.9

_lock = threading.Lock()
_identifier: Any = None
_URL = re.compile(r"\S+://\S+|\S+@\S+|www\.\S+")
# Common codes from the detector mapped to what translation engines use.
ALIASES = {"no": "nb", "nn": "nb"}


def _get() -> Any:
    global _identifier
    with _lock:
        if _identifier is None:
            from py3langid.langid import MODEL_FILE, LanguageIdentifier

            _identifier = LanguageIdentifier.from_model_file(MODEL_FILE, norm_probs=True)
    return _identifier


def detect(text: str) -> str | None:
    """ISO 639-1 code, or None when the text is too short or the answer too unsure."""
    sample = _URL.sub(" ", text[:SAMPLE_CHARS])
    if sum(ch.isalpha() for ch in sample) < MIN_LETTERS:
        return None
    identifier = _get()  # a broken install should fail loudly, not detect nothing
    try:
        code, probability = identifier.classify(sample)
    except Exception:  # odd text: no answer rather than a failure
        return None
    if float(probability) < MIN_PROBABILITY:
        return None
    code = str(code)
    return ALIASES.get(code, code)
