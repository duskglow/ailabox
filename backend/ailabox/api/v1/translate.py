"""Translating a message on request, and Administration → Translation (see ailabox/translate)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from ailabox.api.v1.mail import ReadPrincipal, _own_message, linked_account
from ailabox.auth.sessions import DB, AdminPrincipal, AppSettings
from ailabox.db.models import MessageText
from ailabox.translate import builtin
from ailabox.translate import service as svc
from ailabox.translate.base import NAMES, TranslateError, name
from ailabox.translate.remote import RemoteTranslator

log = logging.getLogger(__name__)

router = APIRouter(tags=["translate"])

_tasks: set[asyncio.Task[None]] = set()


class TranslationOut(BaseModel):
    text: str = Field(description="Plain text. Links and images stay in the original.")
    source: str
    source_name: str
    target: str
    target_name: str
    engine: str


@router.post("/messages/{message_id}/translate", response_model=TranslationOut)
async def translate_message(
    message_id: uuid.UUID, principal: ReadPrincipal, db: DB, settings: AppSettings
) -> TranslationOut:
    """The message translated into your language (made once, then kept)."""
    account = await linked_account(principal, db)
    m = await _own_message(db, account, message_id)
    config = await svc.load(db)
    offer = svc.offer(config, settings, m.lang)
    if offer is None or m.lang is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This message can't be translated.")
    if offer.status != "ready":
        detail = f"The language pack for {offer.lang_name} isn't installed."
        raise HTTPException(status.HTTP_409_CONFLICT, detail=detail)
    text = await db.scalar(select(MessageText.text).where(MessageText.message_id == m.id))
    if not text or not text.strip():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This message has no text.")
    try:
        row = await svc.translate_message(db, settings, config, m.id, text, m.lang)
    except TranslateError as e:
        code = status.HTTP_503_SERVICE_UNAVAILABLE if e.retryable else status.HTTP_502_BAD_GATEWAY
        raise HTTPException(code, detail=str(e)) from e
    return TranslationOut(
        text=row.text, source=row.source, source_name=name(row.source), target=row.target,
        target_name=name(row.target), engine=row.engine,
    )  # fmt: skip


# --- Administration → Translation ---------------------------------------------------

admin = APIRouter(prefix="/admin/translation", tags=["translate"])

Mode = Literal["builtin", "llm", "remote", "off"]


class ConfigIn(BaseModel):
    mode: Mode
    remote_url: str = Field("", max_length=500)
    remote_api_key: str | None = Field(
        None, max_length=500, description="Null keeps the saved key; empty removes it."
    )
    target: str = Field("en", min_length=2, max_length=8)
    read_languages: list[str] = Field(default_factory=list, max_length=50)
    llm_languages: list[str] = Field(
        default_factory=list,
        max_length=50,
        description="Translated by the language model instead (when one may read mail).",
    )


class PackOut(BaseModel):
    key: str
    source: str
    source_name: str
    target: str
    target_name: str
    installed: bool
    installing: bool
    downloaded: int = Field(description="Bytes so far, while installing.")
    size: int = Field(description="Bytes expected, while installing (0: not known yet).")
    error: str = ""


class ConfigOut(BaseModel):
    mode: Mode
    remote_url: str
    has_remote_api_key: bool
    target: str
    read_languages: list[str]
    llm_languages: list[str]
    llm_available: bool = Field(description="A language model may read mail (Administration → AI).")
    installed: list[PackOut]
    languages: dict[str, str] = Field(description="Language names by code.")


def _pack_out(p: builtin.Pack | None, key: str, have: set[str]) -> PackOut:
    source, _, target = key.partition("_")
    done, size, error = builtin.progress.get(key, (0, 0, ""))
    return PackOut(
        key=key, source=source, source_name=p.source_name if p else name(source),
        target=target, target_name=p.target_name if p else name(target), installed=key in have,
        installing=key in builtin.progress and not error, downloaded=done, size=size,
        error=error,
    )  # fmt: skip


async def _out(db: DB, settings: AppSettings) -> ConfigOut:
    config = await svc.load(db)
    have = set(builtin.installed(settings.translation))
    by_key = {p.key: p for p in builtin.cached_index() or []}
    keys = sorted(have | set(builtin.progress))
    return ConfigOut(
        mode=config.mode, remote_url=config.remote_url,
        has_remote_api_key=bool(config.remote_api_key), target=config.target,
        read_languages=config.read_languages, llm_languages=config.llm_languages,
        llm_available=svc.llm_allowed(settings),
        installed=[_pack_out(by_key.get(k), k, have) for k in keys], languages=NAMES,
    )  # fmt: skip


@admin.get("", response_model=ConfigOut)
async def get_translation(principal: AdminPrincipal, db: DB, settings: AppSettings) -> ConfigOut:
    return await _out(db, settings)


@admin.put("", response_model=ConfigOut)
async def put_translation(
    body: ConfigIn, principal: AdminPrincipal, db: DB, settings: AppSettings
) -> ConfigOut:
    old = await svc.load(db)
    url = body.remote_url.strip()
    if body.mode == "remote" and not url.startswith(("http://", "https://")):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Enter the translation server's address, starting with http:// or https://.",
        )
    read = sorted({c.strip().lower() for c in body.read_languages if c.strip()})[:50]
    via_llm = sorted({c.strip().lower() for c in body.llm_languages if c.strip()})[:50]
    config = svc.TranslationConfig(
        mode=body.mode, remote_url=url,
        remote_api_key=old.remote_api_key if body.remote_api_key is None else body.remote_api_key,
        target=body.target.strip().lower(), read_languages=read, llm_languages=via_llm,
    )  # fmt: skip
    await svc.save(db, config)
    return await _out(db, settings)


class AvailableOut(BaseModel):
    """Languages that can be installed for the built-in translator."""

    languages: list[PackOut] = Field(description="One entry per language you can translate from.")


@admin.get("/available", response_model=AvailableOut)
async def available(principal: AdminPrincipal, db: DB, settings: AppSettings) -> AvailableOut:
    config = await svc.load(db)
    try:
        packs = await builtin.index(settings.translation)
    except TranslateError as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e)) from e
    have = set(builtin.installed(settings.translation))
    sources = sorted({p.source for p in packs if p.source != config.target})
    out: list[PackOut] = []
    for source in sources:
        chain = builtin.needed(packs, source, config.target)
        if not chain:
            continue
        key = f"{source}_{config.target}"
        first = chain[0]
        entry = _pack_out(first, key, have)
        entry.installed = builtin.route(have, source, config.target) is not None
        entry.installing = any(p.key in builtin.progress for p in chain)
        out.append(entry)
    return AvailableOut(languages=out)


class InstallIn(BaseModel):
    lang: str = Field(min_length=2, max_length=8, description="The language to translate from.")


class InstallOut(BaseModel):
    packs: list[str] = Field(description="Language packs being downloaded.")


@admin.post("/install", response_model=InstallOut, status_code=status.HTTP_202_ACCEPTED)
async def install(
    body: InstallIn, principal: AdminPrincipal, db: DB, settings: AppSettings
) -> InstallOut:
    """Download what's needed to translate ``lang`` into your language, in the background."""
    config = await svc.load(db)
    try:
        packs = await builtin.index(settings.translation)
    except TranslateError as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e)) from e
    chain = builtin.needed(packs, body.lang.lower(), config.target)
    if not chain:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail=f"No language pack translates {name(body.lang)}."
        )
    have = set(builtin.installed(settings.translation))
    todo = [p for p in chain if p.key not in have and p.key not in builtin.progress]

    async def run() -> None:
        for p in todo:
            try:
                await builtin.install(settings.translation, p)
            except Exception:
                log.exception("Installing language pack %s failed", p.key)
                return

    if todo:
        for p in todo:
            builtin.progress[p.key] = (0, 0, "")
        task = asyncio.create_task(run())
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    return InstallOut(packs=[p.key for p in todo])


@admin.delete("/packs/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def remove(key: str, principal: AdminPrincipal, settings: AppSettings) -> None:
    """Remove a language pack (or forget a failed install)."""
    builtin.progress.pop(key, None)
    builtin.remove(settings.translation, key)


class CheckOut(BaseModel):
    ok: bool
    message: str


class CheckIn(BaseModel):
    mode: Mode
    remote_url: str = Field("", max_length=500)
    remote_api_key: str | None = Field(None, max_length=500)


@admin.post("/check", response_model=CheckOut)
async def check(
    body: CheckIn, principal: AdminPrincipal, db: DB, settings: AppSettings
) -> CheckOut:
    """Try the chosen engine (unsaved settings) on a sample sentence."""
    saved = await svc.load(db)
    try:
        if body.mode == "remote":
            key = saved.remote_api_key if body.remote_api_key is None else body.remote_api_key
            remote = RemoteTranslator(body.remote_url.strip(), key)
            langs = await remote.languages()
            sample = await remote.translate("Guten Morgen, wie geht es dir?", "de", "en")
            return CheckOut(ok=True, message=f"Connected: {len(langs)} languages. “{sample}”")
        if body.mode == "builtin":
            have = builtin.installed(settings.translation)
            if not have:
                return CheckOut(ok=True, message="Ready. Install a language below to use it.")
            return CheckOut(ok=True, message=f"Ready, with {len(have)} language packs installed.")
        if body.mode == "llm":
            config = svc.TranslationConfig(mode="llm")
            engine = svc.translator(config, settings)
            if engine is None:
                return CheckOut(
                    ok=False,
                    message=(
                        "Set up a language model that may read mail first (Administration → AI)."
                    ),
                )
            sample = await engine.translate("Guten Morgen, wie geht es dir?", "de", "en")
            return CheckOut(ok=True, message=f"Works: “{sample}”")
        return CheckOut(ok=True, message="Translation is off.")
    except TranslateError as e:
        return CheckOut(ok=False, message=str(e))
