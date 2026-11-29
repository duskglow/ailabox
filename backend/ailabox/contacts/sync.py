"""Mirror one account's contact cards from Stalwart into the ``contact`` index.

Contacts change in Stalwart from Ailabox, and from phone and desktop apps over
CardDAV, so the worker follows ``ContactCard/changes`` after each mail poll.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import delete, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ailabox.contacts.cards import index_row
from ailabox.db.models import Contact, SyncState
from ailabox.jmap.client import CONTACTS, CORE, JmapClient, JmapError
from ailabox.safe import scrub

log = logging.getLogger(__name__)

USING = (CORE, CONTACTS)
DATA_TYPE = "ContactCard"
PAGE = 256

# The account can't use contacts (no permission in Stalwart): don't retry every poll.
UNSUPPORTED = {"unknownMethod", "accountNotSupportedByMethod", "forbidden", "unknownCapability"}


class ContactSync:
    def __init__(
        self,
        jmap: JmapClient,
        sessionmaker: async_sessionmaker[AsyncSession],
        account_id: uuid.UUID,
        jmap_account_id: str,
    ):
        self.jmap = jmap
        self.sessionmaker = sessionmaker
        self.account_id = account_id
        self.jmap_account_id = jmap_account_id
        self.unsupported = False

    async def sync(self) -> bool:
        """Bring the index up to date. Returns True if anything changed."""
        if self.unsupported:
            return False
        try:
            async with self.sessionmaker() as db:
                row = await db.get(SyncState, (self.account_id, DATA_TYPE))
            if row is not None:
                try:
                    return await self._changes(row.state)
                except JmapError as e:
                    if e.type != "cannotCalculateChanges":
                        raise
                    log.info("Contact state too old for account %s; full sync", self.account_id)
            await self._full()
            return True
        except JmapError as e:
            # Request-level errors carry the full URN (urn:ietf:params:jmap:error:...).
            if e.type.rsplit(":", 1)[-1] in UNSUPPORTED:
                log.warning("Account %s can't use contacts on the server: %s", self.account_id, e)
                self.unsupported = True
                return False
            raise

    async def _call(self, method: str, args: dict[str, Any]) -> dict[str, Any]:
        return await self.jmap.call(method, {"accountId": self.jmap_account_id, **args}, USING)

    async def _get(self, ids: list[str]) -> list[dict[str, Any]]:
        cards: list[dict[str, Any]] = []
        for i in range(0, len(ids), PAGE):
            result = await self._call("ContactCard/get", {"ids": ids[i : i + PAGE]})
            cards.extend(result.get("list") or [])
        return cards

    async def _full(self) -> None:
        # Take the state first: anything that changes while we read is caught next time.
        state = (await self._call("ContactCard/get", {"ids": []}))["state"]
        ids: list[str] = []
        while True:
            page = await self._call("ContactCard/query", {"position": len(ids), "limit": PAGE})
            ids.extend(page.get("ids") or [])
            if not page.get("ids") or len(page["ids"]) < PAGE:
                break
        cards = await self._get(ids)
        async with self.sessionmaker() as db:
            await db.execute(delete(Contact).where(Contact.account_id == self.account_id))
            await self._upsert(db, cards)
            await self._set_state(db, state)
            await db.commit()
        log.info("Account %s: indexed %d contacts", self.account_id, len(cards))

    async def _changes(self, since: str) -> bool:
        changed = False
        while True:
            result = await self._call("ContactCard/changes", {"sinceState": since})
            touched = [*(result.get("created") or []), *(result.get("updated") or [])]
            gone = result.get("destroyed") or []
            cards = await self._get(touched) if touched else []
            missing = set(touched) - {c["id"] for c in cards}
            async with self.sessionmaker() as db:
                await self._upsert(db, cards)
                if gone or missing:
                    await db.execute(
                        delete(Contact).where(
                            Contact.account_id == self.account_id,
                            Contact.jmap_id.in_([*gone, *missing]),
                        )
                    )
                await self._set_state(db, result["newState"])
                await db.commit()
            changed = changed or bool(touched or gone)
            since = result["newState"]
            if not result.get("hasMoreChanges"):
                return changed

    async def _upsert(self, db: AsyncSession, cards: list[dict[str, Any]]) -> None:
        if not cards:
            return
        rows = []
        for card in cards:
            try:
                rows.append(scrub(index_row(card, self.account_id)))
            except Exception:
                log.exception("Contact %s can't be indexed; skipping it", card.get("id"))
        if not rows:
            return

        def upsert(batch: list[dict[str, Any]]) -> Any:
            stmt = insert(Contact).values(batch)
            return stmt.on_conflict_do_update(
                index_elements=["account_id", "jmap_id"],
                set_={
                    k: stmt.excluded[k]
                    for k in ("name", "sort_key", "emails", "organization", "card")
                },
            )

        try:
            async with db.begin_nested():
                await db.execute(upsert(rows))
        except (DBAPIError, UnicodeError):
            for row in rows:  # one bad card mustn't stop the others
                try:
                    async with db.begin_nested():
                        await db.execute(upsert([row]))
                except (DBAPIError, UnicodeError):
                    log.exception("Contact %s: the database refused it", row.get("jmap_id"))

    async def _set_state(self, db: AsyncSession, state: str) -> None:
        stmt = insert(SyncState).values(
            account_id=self.account_id, data_type=DATA_TYPE, state=state
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["account_id", "data_type"],
            set_={"state": stmt.excluded.state, "updated_at": text("now()")},
        )
        await db.execute(stmt)
