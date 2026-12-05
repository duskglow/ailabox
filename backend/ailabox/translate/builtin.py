"""The built-in translator: Argos language packs run with CTranslate2 on the CPU.

A pack translates one direction (Turkish to English, say) and is about 100 to 150 MB.
Packs are downloaded from the Argos package index when you install a language in
Administration → Translation, and kept in ``translation.models_dir``. Languages without a
direct pack are translated through English. A loaded pack uses about 200 to 300 MB of
memory and is unloaded after ``IDLE_SECONDS`` without use.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

from ailabox.config import TranslationSettings
from ailabox.translate.base import TranslateError, join, pieces

log = logging.getLogger(__name__)

MAX_DOWNLOAD = 600 * 1024 * 1024
MAX_UNPACKED = 1500 * 1024 * 1024
INDEX_TTL = 24 * 3600.0
IDLE_SECONDS = 600.0
BATCH = 16
PIVOT = "en"


@dataclass(frozen=True)
class Pack:
    source: str
    target: str
    source_name: str
    target_name: str
    version: str
    links: tuple[str, ...]

    @property
    def key(self) -> str:
        return f"{self.source}_{self.target}"


# --- the index of packs ---------------------------------------------------------------

_index: tuple[float, list[Pack]] | None = None


def cached_index() -> list[Pack] | None:
    """The pack list if it's been fetched already (never fetches: used while reading mail)."""
    return _index[1] if _index else None


def parse_index(data: Any) -> list[Pack]:
    packs: list[Pack] = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        source, target = str(item.get("from_code", "")), str(item.get("to_code", ""))
        links = tuple(
            str(link) for link in item.get("links") or [] if str(link).startswith("https://")
        )
        if not (source.isalpha() and target.isalpha() and links) or len(source + target) > 8:
            continue
        packs.append(
            Pack(
                source,
                target,
                str(item.get("from_name", source))[:60],
                str(item.get("to_name", target))[:60],
                str(item.get("package_version", ""))[:20],
                links,
            )
        )
    return packs


async def index(settings: TranslationSettings, refresh: bool = False) -> list[Pack]:
    """Packs available for download (cached for a day)."""
    global _index
    if _index and not refresh and time.monotonic() - _index[0] < INDEX_TTL:
        return _index[1]
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            r = await client.get(settings.index_url)
            r.raise_for_status()
            packs = parse_index(r.json())
    except (httpx.HTTPError, ValueError) as e:
        if _index:
            return _index[1]
        raise TranslateError(f"Couldn't fetch the list of language packs: {e}", True) from e
    _index = (time.monotonic(), packs)
    return packs


# --- installed packs ----------------------------------------------------------------------


def packs_dir(settings: TranslationSettings) -> Path:
    return Path(settings.models_dir) / "translate"


def installed(settings: TranslationSettings) -> dict[str, dict[str, Any]]:
    """Installed packs by key ("tr_en"), with their metadata."""
    out: dict[str, dict[str, Any]] = {}
    root = packs_dir(settings)
    if not root.is_dir():
        return out
    for d in root.iterdir():
        meta = d / "metadata.json"
        if d.is_dir() and meta.is_file() and not d.name.startswith("."):
            with contextlib.suppress(ValueError, OSError):
                out[d.name] = json.loads(meta.read_text(encoding="utf-8"))
    return out


def route(have: set[str], source: str, target: str) -> list[str] | None:
    """Pack keys to go from source to target: direct, or through English."""
    if f"{source}_{target}" in have:
        return [f"{source}_{target}"]
    if source != PIVOT and target != PIVOT:
        first, second = f"{source}_{PIVOT}", f"{PIVOT}_{target}"
        if first in have and second in have:
            return [first, second]
    return None


def needed(packs: list[Pack], source: str, target: str) -> list[Pack]:
    """The packs to download to translate source into target."""
    by_key = {p.key: p for p in packs}
    if f"{source}_{target}" in by_key:
        return [by_key[f"{source}_{target}"]]
    if source != PIVOT and target != PIVOT:
        chain = [by_key.get(f"{source}_{PIVOT}"), by_key.get(f"{PIVOT}_{target}")]
        if all(chain):
            return [p for p in chain if p]
    return []


# --- installing -----------------------------------------------------------------------------

# Install progress by pack key: (bytes so far, bytes expected or 0, error or "").
progress: dict[str, tuple[int, int, str]] = {}


def _safe_extract(archive: Path, dest: Path) -> Path:
    """Unpack a pack, refusing paths outside ``dest`` and oversized contents.

    Returns the pack's folder (the one holding metadata.json).
    """
    with zipfile.ZipFile(archive) as z:
        total = 0
        for info in z.infolist():
            p = PurePosixPath(info.filename)
            if p.is_absolute() or ".." in p.parts or "\\" in info.filename:
                raise TranslateError(f"The language pack has an unsafe path: {info.filename}")
            total += info.file_size
            if total > MAX_UNPACKED:
                raise TranslateError("The language pack is larger than expected.")
        z.extractall(dest)
    metas = list(dest.rglob("metadata.json"))
    if len(metas) != 1 or len(metas[0].relative_to(dest).parts) > 2:
        raise TranslateError("The language pack isn't laid out as expected.")
    return metas[0].parent


async def install(settings: TranslationSettings, pack: Pack) -> None:
    """Download and unpack one pack. Progress is in ``progress[pack.key]``."""
    root = packs_dir(settings)
    root.mkdir(parents=True, exist_ok=True)
    progress[pack.key] = (0, 0, "")
    work = Path(tempfile.mkdtemp(prefix=".install-", dir=root))
    try:
        archive = work / "pack.zip"
        last_error = ""
        for link in pack.links:
            try:
                await _download(link, archive, pack.key)
                break
            except (httpx.HTTPError, TranslateError, OSError) as e:
                last_error = str(e)
                log.warning("Language pack %s: download from %s failed: %s", pack.key, link, e)
        else:
            raise TranslateError(f"Couldn't download the language pack: {last_error}", True)
        folder = await asyncio.to_thread(_safe_extract, archive, work / "unpacked")
        meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
        if (meta.get("from_code"), meta.get("to_code")) != (pack.source, pack.target):
            raise TranslateError("The language pack isn't the one that was asked for.")
        if not (folder / "model").is_dir() or not (folder / "sentencepiece.model").is_file():
            raise TranslateError("This language pack's format isn't supported.")
        final = root / pack.key
        if final.exists():
            shutil.rmtree(final)
        folder.rename(final)
        progress[pack.key] = (progress[pack.key][0], progress[pack.key][1], "")
        progress.pop(pack.key, None)
        log.info("Installed language pack %s", pack.key)
    except Exception as e:
        done, size, _ = progress.get(pack.key, (0, 0, ""))
        progress[pack.key] = (done, size, str(e)[:300] or "Installing failed.")
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)


async def _download(url: str, dest: Path, key: str) -> None:
    async with (
        httpx.AsyncClient(timeout=httpx.Timeout(60, read=120), follow_redirects=True) as c,
        c.stream("GET", url) as r,
    ):
        r.raise_for_status()
        size = int(r.headers.get("content-length") or 0)
        if size > MAX_DOWNLOAD:
            raise TranslateError("The language pack is larger than expected.")
        done = 0
        with dest.open("wb") as f:
            async for chunk in r.aiter_bytes(1 << 20):
                done += len(chunk)
                if done > MAX_DOWNLOAD:
                    raise TranslateError("The language pack is larger than expected.")
                f.write(chunk)
                progress[key] = (done, size, "")


def remove(settings: TranslationSettings, key: str) -> bool:
    _unload(key)
    target = packs_dir(settings) / key
    if not target.is_dir() or "/" in key or key.startswith("."):
        return False
    shutil.rmtree(target)
    return True


# --- translating ---------------------------------------------------------------------------

_models: dict[str, tuple[Any, Any, float]] = {}
_models_lock = threading.Lock()
_busy = asyncio.Semaphore(1)  # one translation at a time: this is a small server's CPU


def _load(settings: TranslationSettings, key: str) -> tuple[Any, Any]:
    with _models_lock:
        found = _models.get(key)
        if found:
            _models[key] = (found[0], found[1], time.monotonic())
            return found[0], found[1]
        import ctranslate2
        import sentencepiece

        folder = packs_dir(settings) / key
        translator = ctranslate2.Translator(
            str(folder / "model"), device="cpu", inter_threads=1, intra_threads=2
        )
        sp = sentencepiece.SentencePieceProcessor(model_file=str(folder / "sentencepiece.model"))
        _models[key] = (translator, sp, time.monotonic())
        return translator, sp


def _unload(key: str) -> None:
    with _models_lock:
        _models.pop(key, None)


def sweep(idle: float = IDLE_SECONDS) -> int:
    """Unload packs not used for ``idle`` seconds. Returns how many were unloaded."""
    now = time.monotonic()
    with _models_lock:
        stale = [k for k, (_, _, used) in _models.items() if now - used > idle]
        for k in stale:
            del _models[k]
    return len(stale)


def _run(settings: TranslationSettings, key: str, sentences: list[str]) -> list[str]:
    translator, sp = _load(settings, key)
    out: list[str] = []
    for i in range(0, len(sentences), BATCH):
        batch = sentences[i : i + BATCH]
        tokens = [sp.encode(s, out_type=str)[:250] for s in batch]
        results = translator.translate_batch(tokens, beam_size=2, max_decoding_length=300)
        out += [sp.decode(r.hypotheses[0]) if r.hypotheses else "" for r in results]
    return out


class BuiltinTranslator:
    engine = "builtin"

    def __init__(self, settings: TranslationSettings):
        self.settings = settings

    async def translate(self, text: str, source: str, target: str) -> str:
        chain = route(set(installed(self.settings)), source, target)
        if chain is None:
            raise TranslateError("The language pack for this isn't installed.")
        lines = pieces(text)
        flat = [s for line in lines for s in line]
        async with _busy:
            try:
                for key in chain:
                    flat = await asyncio.to_thread(_run, self.settings, key, flat)
            except Exception as e:
                raise TranslateError(f"Translating failed: {e}") from e
        it = iter(flat)
        return join([[next(it) for _ in line] for line in lines])
