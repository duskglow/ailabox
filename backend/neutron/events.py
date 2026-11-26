"""Fan out PostgreSQL notifications from the sync worker to browser event streams."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from typing import Any

import asyncpg  # type: ignore[import-untyped]

from neutron.sync.engine import NOTIFY_CHANNEL

log = logging.getLogger(__name__)


class EventBroker:
    """One LISTEN connection per API process; each browser stream gets a queue."""

    def __init__(self, dsn: str):
        self.dsn = dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
        self._subscribers: dict[uuid.UUID, set[asyncio.Queue[dict[str, Any]]]] = {}
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="event-broker")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def subscribe(self, account_id: uuid.UUID) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.setdefault(account_id, set()).add(q)
        return q

    def unsubscribe(self, account_id: uuid.UUID, q: asyncio.Queue[dict[str, Any]]) -> None:
        subs = self._subscribers.get(account_id)
        if subs:
            subs.discard(q)
            if not subs:
                del self._subscribers[account_id]

    def _dispatch(self, payload: str) -> None:
        try:
            event = json.loads(payload)
            account_id = uuid.UUID(event["account_id"])
        except (ValueError, KeyError):
            return
        for q in list(self._subscribers.get(account_id, ())):
            if q.full():
                continue  # a slow client misses an update; the next one refreshes it
            q.put_nowait(event)

    async def _run(self) -> None:
        delay = 1.0
        while True:
            conn: asyncpg.Connection | None = None
            try:
                conn = await asyncpg.connect(self.dsn)
                await conn.add_listener(NOTIFY_CHANNEL, lambda *a: self._dispatch(a[3]))
                delay = 1.0
                closed = asyncio.Event()
                conn.add_termination_listener(lambda *_, ev=closed: ev.set())
                await closed.wait()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("Event listener disconnected (%s); retrying", e)
            finally:
                if conn is not None and not conn.is_closed():
                    await conn.close()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
