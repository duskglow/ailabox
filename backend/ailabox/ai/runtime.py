"""AI settings chosen in the app, stored in the database.

The ``[ai]`` section of ailabox.toml (or AILABOX_AI__* variables) is only a starting
point: what an administrator saves in Administration → AI is stored here and wins. Every
process (the API, the worker) checks for changes every few seconds and switches over
without a restart. API keys are stored encrypted with the instance secret key.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from pydantic import SecretStr, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ailabox import keys
from ailabox.config import AISettings, Settings
from ailabox.db.models import InstanceSetting, utcnow

log = logging.getLogger(__name__)

KEY = "ai_settings"
SECRET_FIELDS = ("api_key", "embedding_api_key")
CONTEXT = "ai settings"
POLL_SECONDS = 10.0

# The settings each process started with (from the file), by its Settings object.
_from_file: dict[int, tuple[Settings, AISettings]] = {}


def file_settings(settings: Settings) -> AISettings:
    """What ailabox.toml and the environment say, before anything saved in the app."""
    found = _from_file.get(id(settings))
    if found is None or found[0] is not settings:  # ids are reused once objects are gone
        found = (settings, settings.ai.model_copy(deep=True))
        _from_file[id(settings)] = found
    return found[1]


def _plain(ai: AISettings) -> dict[str, Any]:
    data = ai.model_dump()
    for name in SECRET_FIELDS:
        value = data.get(name)
        data[name] = value.get_secret_value() if isinstance(value, SecretStr) else (value or "")
    return data


async def load(db: AsyncSession, base: AISettings) -> tuple[AISettings, datetime | None]:
    """The effective settings: saved ones over ``base``. Also when they were saved."""
    row = await db.get(InstanceSetting, KEY)
    if row is None:
        return base, None
    data = dict(row.value)
    for name in SECRET_FIELDS:
        sealed = data.get(name)
        try:
            data[name] = keys.decrypt(str(sealed), CONTEXT) if sealed else ""
        except ValueError:
            log.warning("A saved AI key can't be read (secret key changed?); enter it again")
            data[name] = ""
    try:
        return AISettings.model_validate({**_plain(base), **data}), row.updated_at
    except ValidationError:
        log.exception("Saved AI settings are invalid; using the configuration file's")
        return base, row.updated_at


async def save(db: AsyncSession, ai: AISettings) -> None:
    data = _plain(ai)
    for name in SECRET_FIELDS:
        data[name] = keys.encrypt(data[name], CONTEXT) if data[name] else ""
    row = await db.get(InstanceSetting, KEY)
    if row is None:
        db.add(InstanceSetting(key=KEY, value=data))
    else:
        row.value = data
        row.updated_at = utcnow()
    await db.commit()


async def reset(db: AsyncSession) -> None:
    """Forget what was saved in the app: the configuration file applies again."""
    await db.execute(delete(InstanceSetting).where(InstanceSetting.key == KEY))
    await db.commit()


async def saved_at(db: AsyncSession) -> datetime | None:
    stamp: datetime | None = await db.scalar(
        select(InstanceSetting.updated_at).where(InstanceSetting.key == KEY)
    )
    return stamp


async def apply(settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]) -> bool:
    """Bring ``settings.ai`` up to date. Returns True if it changed."""
    base = file_settings(settings)
    async with sessionmaker() as db:
        await keys.load_secret_key(db, settings)
        ai, _ = await load(db, base)
    if _plain(ai) == _plain(settings.ai):
        return False
    settings.ai = ai
    return True


async def watch(
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
    on_change: Callable[[], None] | None = None,
) -> None:
    """Re-read the settings whenever they're saved (checked every few seconds)."""
    seen: str | datetime | None = "unknown"
    while True:
        try:
            async with sessionmaker() as db:
                stamp = await saved_at(db)
            if stamp != seen:
                seen = stamp
                if await apply(settings, sessionmaker) and on_change is not None:
                    log.info("AI settings changed; using the new ones")
                    on_change()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Checking for new AI settings failed")
        await asyncio.sleep(POLL_SECONDS)


def start_watching(
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
    on_change: Callable[[], None] | None = None,
) -> asyncio.Task[None]:
    file_settings(settings)  # remember the file's values before anything changes them
    return asyncio.create_task(watch(settings, sessionmaker, on_change), name="ai-settings")


async def stop_watching(task: asyncio.Task[None] | None) -> None:
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
