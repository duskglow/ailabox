"""Administration → Translation, and translating a message (once; the result is kept)."""

from __future__ import annotations

import logging
import uuid
from typing import Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox import keys
from ailabox.ai.providers import llm_from_settings
from ailabox.config import Settings
from ailabox.db.models import InstanceSetting, MessageTranslation, utcnow
from ailabox.translate import builtin
from ailabox.translate.base import TranslateError, Translator, name
from ailabox.translate.llm import LLMTranslator
from ailabox.translate.remote import RemoteTranslator

log = logging.getLogger(__name__)

KEY = "translation"
CONTEXT = "translation settings"
Mode = Literal["builtin", "llm", "remote", "off"]


class TranslationConfig(BaseModel):
    mode: Mode = "builtin"
    remote_url: str = Field("", max_length=500)
    remote_api_key: str = Field("", max_length=500)
    target: str = Field("en", min_length=2, max_length=8)
    read_languages: list[str] = Field(default_factory=lambda: ["en"], max_length=50)
    # Languages the main engine handles badly (small translation models struggle with
    # Japanese, Korean and Chinese): these go to the language model when one may read
    # mail.
    llm_languages: list[str] = Field(default_factory=lambda: ["ja", "ko", "zh"], max_length=50)


def mode_for(config: TranslationConfig, settings: Settings, lang: str) -> Mode:
    """Which engine translates lang."""
    if config.mode != "off" and lang in config.llm_languages and llm_allowed(settings):
        return "llm"
    return config.mode


async def load(db: AsyncSession) -> TranslationConfig:
    row = await db.get(InstanceSetting, KEY)
    if row is None:
        return TranslationConfig()
    data = dict(row.value)
    sealed = str(data.get("remote_api_key") or "")
    try:
        data["remote_api_key"] = keys.decrypt(sealed, CONTEXT) if sealed else ""
    except ValueError:
        log.warning("The saved translation server key can't be read; enter it again")
        data["remote_api_key"] = ""
    try:
        return TranslationConfig.model_validate(data)
    except ValidationError:
        log.exception("Saved translation settings are invalid; using defaults")
        return TranslationConfig()


async def save(db: AsyncSession, config: TranslationConfig) -> None:
    data = config.model_dump()
    key = data["remote_api_key"]
    data["remote_api_key"] = keys.encrypt(key, CONTEXT) if key else ""
    row = await db.get(InstanceSetting, KEY)
    if row is None:
        db.add(InstanceSetting(key=KEY, value=data))
    else:
        row.value = data
        row.updated_at = utcnow()
    await db.commit()


def llm_allowed(settings: Settings) -> bool:
    return settings.ai.llm_provider != "none" and settings.ai.llm_classification


def translator(
    config: TranslationConfig, settings: Settings, mode: Mode | None = None
) -> Translator | None:
    mode = mode or config.mode
    if mode == "builtin":
        return builtin.BuiltinTranslator(settings.translation)
    if mode == "remote" and config.remote_url:
        return RemoteTranslator(config.remote_url, config.remote_api_key)
    if mode == "llm" and llm_allowed(settings):
        llm = llm_from_settings(settings.ai)
        return LLMTranslator(llm) if llm else None
    return None


class Offer(BaseModel):
    lang: str
    lang_name: str
    target: str
    target_name: str
    status: Literal["ready", "not_installed", "unsupported"] = Field(
        description="ready: can translate now; not_installed: an administrator can install "
        "the language pack; unsupported: no pack exists for this language."
    )
    engine: Mode


def offer(config: TranslationConfig, settings: Settings, lang: str | None) -> Offer | None:
    """Whether to offer translating a message written in ``lang``, and how ready it is."""
    if not lang or config.mode == "off" or lang == config.target:
        return None
    if lang in config.read_languages:
        return None
    status: Literal["ready", "not_installed", "unsupported"] = "ready"
    mode = mode_for(config, settings, lang)
    if mode == "builtin":
        have = set(builtin.installed(settings.translation))
        if builtin.route(have, lang, config.target) is None:
            packs = builtin.cached_index()
            available = packs is None or bool(builtin.needed(packs, lang, config.target))
            status = "not_installed" if available else "unsupported"
    elif translator(config, settings, mode) is None:
        return None
    return Offer(
        lang=lang, lang_name=name(lang), target=config.target,
        target_name=name(config.target), status=status, engine=mode,
    )  # fmt: skip


async def translate_message(
    db: AsyncSession,
    settings: Settings,
    config: TranslationConfig,
    message_id: uuid.UUID,
    text: str,
    source: str,
) -> MessageTranslation:
    """The message's translation into the configured language, made once and kept."""
    target = config.target
    found = await db.get(MessageTranslation, (message_id, target))
    if found is not None:
        return found
    engine = translator(config, settings, mode_for(config, settings, source))
    if engine is None:
        raise TranslateError("Translation isn't set up.")
    translated = (await engine.translate(text, source, target)).strip()
    if not translated:
        raise TranslateError("The translation came back empty.")
    stmt = insert(MessageTranslation).values(
        message_id=message_id, target=target, source=source, text=translated,
        engine=engine.engine, created_at=utcnow(),
    )  # fmt: skip
    await db.execute(stmt.on_conflict_do_nothing())
    await db.commit()
    row = await db.get(MessageTranslation, (message_id, target))
    assert row is not None
    return row
