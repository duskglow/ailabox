"""Mirror one account's mailboxes and email metadata from Stalwart into PostgreSQL.

Stalwart stays the source of truth. The index here can be dropped and rebuilt with a
full sync at any time.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ailabox.db.models import Mailbox, Message, SyncState
from ailabox.jmap.client import JmapClient, JmapError
from ailabox.pgp.store import collect_autocrypt

log = logging.getLogger(__name__)

BATCH = 256
NOTIFY_CHANNEL = "ailabox_events"

EMAIL_PROPERTIES = [
    "id",
    "blobId",
    "threadId",
    "mailboxIds",
    "keywords",
    "size",
    "receivedAt",
    "messageId",
    "inReplyTo",
    "references",
    "from",
    "to",
    "cc",
    "bcc",
    "replyTo",
    "subject",
    "sentAt",
    "hasAttachment",
    "preview",
    "header:List-Id:asText",
    "header:Autocrypt:asText",
]

MAILBOX_PROPERTIES = [
    "id",
    "name",
    "parentId",
    "role",
    "sortOrder",
    "totalEmails",
    "unreadEmails",
    "totalThreads",
    "unreadThreads",
]


def _addresses(value: Any) -> list[dict[str, str]]:
    if not value:
        return []
    return [{"name": a.get("name") or "", "email": a.get("email") or ""} for a in value]


def _when(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _list_id(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    if "<" in value and ">" in value:
        return value[value.rindex("<") + 1 : value.rindex(">")].strip() or None
    return value or None


def email_row(e: dict[str, Any], account_id: uuid.UUID) -> dict[str, Any]:
    """Convert a JMAP Email object into a ``message`` row."""
    keywords = sorted(k for k, on in (e.get("keywords") or {}).items() if on)
    lowered = {k.lower() for k in keywords}
    message_ids = e.get("messageId") or []
    received = _when(e.get("receivedAt"))
    return {
        "account_id": account_id,
        "jmap_id": e["id"],
        "thread_jmap_id": e.get("threadId") or e["id"],
        "blob_id": e.get("blobId") or "",
        "mailbox_ids": sorted(k for k, on in (e.get("mailboxIds") or {}).items() if on),
        "keywords": keywords,
        "is_seen": "$seen" in lowered,
        "is_flagged": "$flagged" in lowered,
        "is_draft": "$draft" in lowered,
        "is_answered": "$answered" in lowered,
        "message_id_header": message_ids[0] if message_ids else None,
        "in_reply_to": e.get("inReplyTo") or [],
        "references": e.get("references") or [],
        "subject": e.get("subject") or "",
        "from_": _addresses(e.get("from")),
        "to": _addresses(e.get("to")),
        "cc": _addresses(e.get("cc")),
        "bcc": _addresses(e.get("bcc")),
        "reply_to": _addresses(e.get("replyTo")),
        "sent_at": _when(e.get("sentAt")),
        "received_at": received or datetime.now().astimezone(),
        "size": int(e.get("size") or 0),
        "preview": e.get("preview") or "",
        "has_attachment": bool(e.get("hasAttachment")),
        "list_id": _list_id(e.get("header:List-Id:asText")),
    }


def mailbox_row(m: dict[str, Any], account_id: uuid.UUID) -> dict[str, Any]:
    return {
        "account_id": account_id,
        "jmap_id": m["id"],
        "parent_jmap_id": m.get("parentId"),
        "name": m.get("name") or "",
        "role": m.get("role"),
        "sort_order": int(m.get("sortOrder") or 0),
        "total_emails": int(m.get("totalEmails") or 0),
        "unread_emails": int(m.get("unreadEmails") or 0),
        "total_threads": int(m.get("totalThreads") or 0),
        "unread_threads": int(m.get("unreadThreads") or 0),
    }


class AccountSync:
    """Synchronises one Ailabox account with its Stalwart account."""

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

    async def sync(self) -> bool:
        """Bring the index up to date. Returns True if anything changed."""
        changed = await self.sync_mailboxes()
        changed = await self.sync_emails() or changed
        if changed:
            await self._notify(["Mailbox", "Email"])
        return changed

    # --- state ---------------------------------------------------------------------

    async def _get_state(self, db: AsyncSession, data_type: str) -> str | None:
        row = await db.get(SyncState, (self.account_id, data_type))
        return row.state if row else None

    async def _set_state(self, db: AsyncSession, data_type: str, state: str) -> None:
        stmt = insert(SyncState).values(
            account_id=self.account_id, data_type=data_type, state=state
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["account_id", "data_type"],
            set_={"state": stmt.excluded.state, "updated_at": text("now()")},
        )
        await db.execute(stmt)

    async def _notify(self, types: list[str]) -> None:
        payload = json.dumps({"account_id": str(self.account_id), "types": types})
        async with self.sessionmaker() as db:
            await db.execute(text("SELECT pg_notify(:c, :p)"), {"c": NOTIFY_CHANNEL, "p": payload})
            await db.commit()

    # --- mailboxes -----------------------------------------------------------------

    async def sync_mailboxes(self) -> bool:
        async with self.sessionmaker() as db:
            since = await self._get_state(db, "Mailbox")
        if since is not None:
            try:
                return await self._mailbox_changes(since)
            except JmapError as e:
                if e.type != "cannotCalculateChanges":
                    raise
                log.info("Mailbox state too old for account %s; full sync", self.account_id)
        await self._mailbox_full()
        return True

    async def _mailbox_full(self) -> None:
        result = await self.jmap.call(
            "Mailbox/get",
            {"accountId": self.jmap_account_id, "ids": None, "properties": MAILBOX_PROPERTIES},
        )
        rows = [mailbox_row(m, self.account_id) for m in result["list"]]
        async with self.sessionmaker() as db:
            await self._upsert_mailboxes(db, rows)
            keep = [r["jmap_id"] for r in rows]
            await db.execute(
                delete(Mailbox).where(
                    Mailbox.account_id == self.account_id, Mailbox.jmap_id.not_in(keep)
                )
            )
            await self._set_state(db, "Mailbox", result["state"])
            await db.commit()

    async def _mailbox_changes(self, since: str) -> bool:
        changed = False
        while True:
            result = await self.jmap.call(
                "Mailbox/changes", {"accountId": self.jmap_account_id, "sinceState": since}
            )
            ids = result.get("created", []) + result.get("updated", [])
            destroyed = result.get("destroyed", [])
            rows: list[dict[str, Any]] = []
            if ids:
                got = await self.jmap.call(
                    "Mailbox/get",
                    {
                        "accountId": self.jmap_account_id,
                        "ids": ids,
                        "properties": MAILBOX_PROPERTIES,
                    },
                )
                rows = [mailbox_row(m, self.account_id) for m in got["list"]]
            async with self.sessionmaker() as db:
                if rows:
                    await self._upsert_mailboxes(db, rows)
                if destroyed:
                    await db.execute(
                        delete(Mailbox).where(
                            Mailbox.account_id == self.account_id, Mailbox.jmap_id.in_(destroyed)
                        )
                    )
                await self._set_state(db, "Mailbox", result["newState"])
                await db.commit()
            changed = changed or bool(rows or destroyed)
            since = result["newState"]
            if not result.get("hasMoreChanges"):
                return changed

    async def _upsert_mailboxes(self, db: AsyncSession, rows: list[dict[str, Any]]) -> None:
        stmt = insert(Mailbox).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=["account_id", "jmap_id"],
            set_={k: stmt.excluded[k] for k in rows[0] if k not in ("account_id", "jmap_id")},
        )
        await db.execute(stmt)

    # --- emails --------------------------------------------------------------------

    async def sync_emails(self) -> bool:
        async with self.sessionmaker() as db:
            since = await self._get_state(db, "Email")
        if since is None:
            await self._email_full()
            async with self.sessionmaker() as db:
                since = await self._get_state(db, "Email")
            assert since is not None
            await self._email_changes(since)  # catch changes made during the full sync
            return True
        try:
            return await self._email_changes(since)
        except JmapError as e:
            if e.type != "cannotCalculateChanges":
                raise
            log.info("Email state too old for account %s; full resync", self.account_id)
            await self._email_full()
            return True

    async def _email_full(self) -> None:
        # Record the state first, so changes during the copy are picked up afterwards.
        state = (await self.jmap.call("Email/get", {"accountId": self.jmap_account_id, "ids": []}))[
            "state"
        ]
        seen: list[str] = []
        position = 0
        while True:
            responses = await self.jmap.request(
                [
                    [
                        "Email/query",
                        {
                            "accountId": self.jmap_account_id,
                            "sort": [{"property": "receivedAt", "isAscending": False}],
                            "position": position,
                            "limit": BATCH,
                        },
                        "q",
                    ],
                    [
                        "Email/get",
                        {
                            "accountId": self.jmap_account_id,
                            "#ids": {"resultOf": "q", "name": "Email/query", "path": "/ids"},
                            "properties": EMAIL_PROPERTIES,
                        },
                        "g",
                    ],
                ]
            )
            for name, args, _ in responses:
                if name == "error":
                    raise JmapError(args.get("type", "unknown"), args.get("description", ""))
            query, got = responses[0][1], responses[1][1]
            rows = [email_row(e, self.account_id) for e in got["list"]]
            if rows:
                async with self.sessionmaker() as db:
                    await self._upsert_emails(db, rows)
                    await db.commit()
            seen.extend(r["jmap_id"] for r in rows)
            position += len(query["ids"])
            log.info("Account %s: indexed %d messages", self.account_id, position)
            if not query["ids"] or len(query["ids"]) < BATCH:
                break
        async with self.sessionmaker() as db:
            # Remove index rows for mail that no longer exists in Stalwart.
            existing = set(
                (
                    await db.scalars(
                        select(Message.jmap_id).where(Message.account_id == self.account_id)
                    )
                ).all()
            )
            gone = list(existing - set(seen))
            for i in range(0, len(gone), 1000):
                await db.execute(
                    delete(Message).where(
                        Message.account_id == self.account_id,
                        Message.jmap_id.in_(gone[i : i + 1000]),
                    )
                )
            await self._set_state(db, "Email", state)
            await db.commit()

    async def _email_changes(self, since: str) -> bool:
        changed = False
        while True:
            result = await self.jmap.call(
                "Email/changes",
                {"accountId": self.jmap_account_id, "sinceState": since, "maxChanges": 1000},
            )
            ids = result.get("created", []) + result.get("updated", [])
            destroyed = result.get("destroyed", [])
            rows: list[dict[str, Any]] = []
            fetched: list[dict[str, Any]] = []
            for i in range(0, len(ids), BATCH):
                got = await self.jmap.call(
                    "Email/get",
                    {
                        "accountId": self.jmap_account_id,
                        "ids": ids[i : i + BATCH],
                        "properties": EMAIL_PROPERTIES,
                    },
                )
                rows.extend(email_row(e, self.account_id) for e in got["list"])
                fetched.extend(got["list"])
            async with self.sessionmaker() as db:
                if rows:
                    await self._upsert_emails(db, rows)
                created_set = set(result.get("created", []))
                try:
                    await collect_autocrypt(
                        db, self.account_id, [e for e in fetched if e["id"] in created_set]
                    )
                except Exception:
                    log.exception("Account %s: reading Autocrypt headers failed", self.account_id)
                created = result.get("created", [])
                if created:
                    # Newly arrived inbox mail is queued for rules. Only recent mail:
                    # an import of old messages also shows up as "created".
                    await db.execute(
                        text(
                            """
                            UPDATE message
                            SET rules_pending = true, ai_pending = true, push_pending = true
                            WHERE account_id = :a AND jmap_id = ANY(:ids) AND NOT is_draft
                              AND received_at > now() - interval '1 day'
                              AND mailbox_ids && CAST(ARRAY(
                                    SELECT jmap_id FROM mailbox
                                    WHERE account_id = :a AND role = 'inbox') AS varchar[])
                            """
                        ),
                        {"a": self.account_id, "ids": created},
                    )
                if destroyed:
                    await db.execute(
                        delete(Message).where(
                            Message.account_id == self.account_id, Message.jmap_id.in_(destroyed)
                        )
                    )
                await self._set_state(db, "Email", result["newState"])
                await db.commit()
            changed = changed or bool(rows or destroyed)
            since = result["newState"]
            if not result.get("hasMoreChanges"):
                return changed

    async def _upsert_emails(self, db: AsyncSession, rows: list[dict[str, Any]]) -> None:
        # The "from" column is mapped to the attribute "from_".
        values = [{("from" if k == "from_" else k): v for k, v in r.items()} for r in rows]
        stmt = insert(Message.__table__).values(values)  # type: ignore[arg-type]
        update_cols = [k for k in values[0] if k not in ("account_id", "jmap_id")]
        stmt = stmt.on_conflict_do_update(
            index_elements=["account_id", "jmap_id"],
            set_={**{k: stmt.excluded[k] for k in update_cols}, "updated_at": text("now()")},
        )
        await db.execute(stmt)
