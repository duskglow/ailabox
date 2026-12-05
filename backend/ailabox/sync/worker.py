"""The sync worker: keeps every linked account's index current.

Each linked account has a loop that asks Stalwart for changes every
stalwart.sync_poll_seconds. One ``Email/changes`` call is cheap when nothing changed.

The worker also listens on Stalwart's push (EventSource) stream and wakes an account's
loop early when an event names it. As of Stalwart 1.2, an administrator's stream only
reports the administrator's own accounts, not accounts it reaches by ``accountId``, so
polling is what delivers new mail. Real-time push needs a per-user credential
(planned).

After each poll the loop also wakes snoozed conversations and settles scheduled sends
(ailabox/mail/later.py), so both happen within one poll interval of their time, and
follows contact changes (ailabox/contacts).

Imports (ailabox/importer) run here too, one at a time, picked up from the database.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import uuid

from sqlalchemy import select

from ailabox.ai import runtime as ai_runtime
from ailabox.ai.providers import embedder_from_settings, llm_from_settings
from ailabox.config import Settings
from ailabox.contacts.sync import ContactSync
from ailabox.db import engine as db_engine
from ailabox.db.models import Account
from ailabox.importer.engine import claim_job, run_job
from ailabox.jmap.client import JmapClient
from ailabox.mail import later
from ailabox.search.indexer import Indexer
from ailabox.stalwart import client_for
from ailabox.sync.engine import AccountSync

log = logging.getLogger(__name__)

ACCOUNT_RESCAN_SECONDS = 5
IMPORT_POLL_SECONDS = 5


def stale(running: dict[uuid.UUID, str], wanted: dict[uuid.UUID, str]) -> list[uuid.UUID]:
    """Accounts whose tasks run for a mailbox they no longer have."""
    return [a for a, jmap_id in running.items() if wanted.get(a) != jmap_id]


class Worker:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.jmap: JmapClient = client_for(settings)
        self.wakeups: dict[str, asyncio.Event] = {}  # by JMAP account id
        self.tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self.index_tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self.index_wakeups: dict[uuid.UUID, asyncio.Event] = {}
        self.running_for: dict[uuid.UUID, str] = {}  # the mailbox each account's tasks use
        self.indexer: Indexer | None = None

    async def run(self) -> None:
        db_engine.init_engine(self.settings)
        # AI settings saved in the app win over the configuration file's, and are
        # followed while the worker runs.
        ai_runtime.file_settings(self.settings)
        await ai_runtime.apply(self.settings, db_engine.session_factory())
        self.indexer = Indexer(
            self.jmap,
            db_engine.session_factory(),
            self.settings,
            embedder_from_settings(self.settings.ai),
        )
        ai_watch = ai_runtime.start_watching(
            self.settings, db_engine.session_factory(), self._ai_changed
        )
        push = asyncio.create_task(self._push_loop(), name="push")
        imports = asyncio.create_task(self._import_loop(), name="imports")
        try:
            while True:
                await self._start_new_accounts()
                await asyncio.sleep(ACCOUNT_RESCAN_SECONDS)
        finally:
            ai_watch.cancel()
            push.cancel()
            imports.cancel()
            for t in [*self.tasks.values(), *self.index_tasks.values()]:
                t.cancel()
            await self.jmap.aclose()
            await db_engine.dispose_engine()

    def _ai_changed(self) -> None:
        if self.indexer is not None:
            self.indexer.embedder = embedder_from_settings(self.settings.ai)
            self.indexer.llm = llm_from_settings(self.settings.ai)
        for wake in self.index_wakeups.values():
            wake.set()  # new models may have work to do (e.g. embedding everything again)

    async def _start_new_accounts(self) -> None:
        async with db_engine.session_factory()() as db:
            rows = (
                await db.execute(
                    select(Account.id, Account.jmap_account_id).where(
                        Account.jmap_account_id.is_not(None)
                    )
                )
            ).all()
        wanted = {account_id: jmap_id for account_id, jmap_id in rows if jmap_id is not None}
        # Removed, unlinked, or linked to another mailbox: stop what runs for the old one.
        for account_id in stale(self.running_for, wanted):
            log.info("Account %s: mailbox removed or changed; stopping its sync", account_id)
            for tasks in (self.tasks, self.index_tasks):
                task = tasks.pop(account_id, None)
                if task is not None:
                    task.cancel()
            self.index_wakeups.pop(account_id, None)
            self.running_for.pop(account_id, None)
        for account_id, jmap_id in wanted.items():
            self.running_for[account_id] = jmap_id
            task = self.tasks.get(account_id)
            if task is None or task.done():
                self.wakeups.setdefault(jmap_id, asyncio.Event())
                self.tasks[account_id] = asyncio.create_task(
                    self._account_loop(account_id, jmap_id), name=f"sync-{account_id}"
                )
            itask = self.index_tasks.get(account_id)
            if self.indexer is not None and (itask is None or itask.done()):
                wake = self.index_wakeups.setdefault(account_id, asyncio.Event())
                self.index_tasks[account_id] = asyncio.create_task(
                    self.indexer.run_account(account_id, jmap_id, wake),
                    name=f"index-{account_id}",
                )

    async def _account_loop(self, account_id: uuid.UUID, jmap_id: str) -> None:
        syncer = AccountSync(self.jmap, db_engine.session_factory(), account_id, jmap_id)
        contacts = ContactSync(self.jmap, db_engine.session_factory(), account_id, jmap_id)
        wake = self.wakeups[jmap_id]
        interval = self.settings.stalwart.sync_poll_seconds
        failures = 0
        while True:
            wake.clear()
            try:
                if await syncer.sync():
                    log.info("Account %s: index updated", account_id)
                    if account_id in self.index_wakeups:
                        self.index_wakeups[account_id].set()
                failures = 0
                try:
                    await later.run_due(self.jmap, db_engine.session_factory(), account_id, jmap_id)
                except Exception:
                    log.exception("Account %s: snooze and scheduled-send check failed", account_id)
                try:
                    await contacts.sync()
                except Exception:
                    log.exception("Account %s: contact sync failed", account_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                failures += 1
                log.exception("Account %s: sync failed (attempt %d)", account_id, failures)
            delay = interval if failures == 0 else min(300, 5 * 2**failures)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(wake.wait(), timeout=delay)

    async def _import_loop(self) -> None:
        """Run queued imports one at a time (they're long, and gentle on the source)."""
        while True:
            try:
                job_id = await claim_job(db_engine.session_factory())
                if job_id is not None:
                    log.info("Starting import %s", job_id)
                    await run_job(self.jmap, db_engine.session_factory(), self.settings, job_id)
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Import loop failed")
            await asyncio.sleep(IMPORT_POLL_SECONDS)

    async def _push_loop(self) -> None:
        failures = 0
        while True:
            try:
                async for change in self.jmap.events():
                    failures = 0
                    for jmap_id in (change.get("changed") or {}).keys():
                        event = self.wakeups.get(jmap_id)
                        if event is not None:
                            event.set()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                failures += 1
                log.warning("Push connection lost (%s); relying on polling", e)
            await asyncio.sleep(min(300, 2**failures + random.random()))  # noqa: S311


def run_worker(settings: Settings) -> None:
    asyncio.run(Worker(settings).run())
