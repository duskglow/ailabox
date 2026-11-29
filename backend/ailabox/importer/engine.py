"""Running an import.

For each source folder, in the order ``folders.plan_folders`` gives:

1. Read the headers of messages not yet seen in this folder (by uid, so a re-run picks
   up only new mail, and an interrupted import resumes where it stopped).
2. A message already in the mailbox (imported before, or already there, matched by
   Message-ID) only gets this folder's label or folder added. In "All Mail" it's left
   alone.
3. Anything else is fetched whole and stored with its flags and original date.

The source is never changed. Progress, counts and problems are recorded per folder so
the web app can show them and you can compare totals with the source.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import BigInteger, cast, func, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ailabox import keys
from ailabox.config import Settings
from ailabox.db.models import Account, ImportFolder, ImportJob, ImportSeen, utcnow
from ailabox.importer.folders import FolderPlan, plan_folder, plan_folders
from ailabox.importer.sources import (
    MAX_MESSAGE,
    Header,
    ImapSettings,
    ImapSource,
    MaildirSource,
    MboxSource,
    Source,
    SourceError,
    message_key,
    normalise_message_id,
)
from ailabox.jmap.client import JmapClient, JmapError

log = logging.getLogger(__name__)

BATCH = 50
MAX_PROBLEMS = 100
STALE = timedelta(minutes=3)  # a running job with no heartbeat for this long is taken over
SECRET_CONTEXT = "import-source"  # noqa: S105 - a label, not a secret
CREATE_NAMES = {
    "inbox": "Inbox", "sent": "Sent", "drafts": "Drafts", "junk": "Spam",
    "trash": "Trash", "archive": "Archive",
}  # fmt: skip
FLAG_KEYWORDS = {
    "\\seen": "$seen", "\\flagged": "$flagged", "\\answered": "$answered",
    "\\draft": "$draft", "$forwarded": "$forwarded",
}  # fmt: skip

Progress = Callable[[str, int, int], None]  # folder, done, total


class Cancelled(Exception):
    pass


def keywords(flags: set[str], role: str | None) -> dict[str, bool]:
    out = {FLAG_KEYWORDS[f]: True for f in flags if f in FLAG_KEYWORDS}
    if role == "junk":
        out["$junk"] = True
    return out


async def build_source(db: AsyncSession, settings: Settings, job: ImportJob) -> Source:
    s = job.source
    if job.kind == "imap":
        await keys.load_secret_key(db, settings)
        if not job.secret:
            raise SourceError("The password for this import isn't stored; enter it again.")
        try:
            password = keys.decrypt(job.secret, SECRET_CONTEXT)
        except ValueError as e:
            raise SourceError(f"{e}. Enter the password again.") from e
        return ImapSource(
            ImapSettings(
                host=s["host"],
                port=int(s["port"]),
                security=s["security"],
                verify_tls=bool(s["verify_tls"]),
                username=s["username"],
                password=password,
            )
        )
    if job.kind == "mbox":
        return MboxSource(Path(s["path"]))
    if job.kind == "maildir":
        return MaildirSource(Path(s["path"]))
    raise SourceError(f"Unknown import kind {job.kind!r}.")


@dataclass
class _Mailbox:
    id: str
    name: str
    parent: str | None
    role: str | None


class Targets:
    """Finds, or creates, the mailbox each folder's mail goes to."""

    def __init__(self, jmap: JmapClient, jmap_account: str):
        self.jmap = jmap
        self.account = jmap_account
        self.boxes: list[_Mailbox] = []

    async def load(self) -> None:
        got = await self.jmap.call(
            "Mailbox/get",
            {"accountId": self.account, "ids": None, "properties": ["name", "parentId", "role"]},
        )
        self.boxes = [
            _Mailbox(b["id"], b["name"], b.get("parentId"), b.get("role")) for b in got["list"]
        ]

    async def _create(self, name: str, parent: str | None, role: str | None) -> str:
        spec: dict[str, Any] = {"name": name, "parentId": parent}
        if role:
            spec["role"] = role
        result = await self.jmap.call(
            "Mailbox/set", {"accountId": self.account, "create": {"m": spec}}
        )
        made = (result.get("created") or {}).get("m")
        if not made:
            problem = (result.get("notCreated") or {}).get("m") or {}
            raise SourceError(
                f"Couldn't create the folder {name!r}: {problem.get('description') or problem}"
            )
        self.boxes.append(_Mailbox(made["id"], name, parent, role))
        new_id: str = made["id"]
        return new_id

    async def resolve(self, plan: FolderPlan) -> str:
        if plan.kind in ("role", "all"):
            found = next((b.id for b in self.boxes if b.role == plan.target), None)
            return found or await self._create(
                CREATE_NAMES.get(plan.target, plan.target.capitalize()), None, plan.target
            )
        parent: str | None = None
        for part in [p for p in plan.target.split("/") if p]:
            child = next(
                (
                    b.id
                    for b in self.boxes
                    if b.parent == parent and b.name.lower() == part.lower() and not b.role
                ),
                None,
            )
            parent = child or await self._create(part, parent, None)
        assert parent is not None
        return parent


class Importer:
    def __init__(
        self,
        jmap: JmapClient,
        sessionmaker: async_sessionmaker[AsyncSession],
        job_id: uuid.UUID,
        progress: Progress | None = None,
    ):
        self.jmap = jmap
        self.sessionmaker = sessionmaker
        self.job_id = job_id
        self.progress = progress

    async def run(self, source: Source) -> None:
        async with self.sessionmaker() as db:
            job = await db.get(ImportJob, self.job_id)
            assert job is not None
            account = await db.get(Account, job.account_id)
            if account is None or not account.jmap_account_id:
                raise SourceError("No mailbox is linked to import into.")
            self.account_id = account.id
            self.jmap_account = account.jmap_account_id
            override = job.source.get("into")
        folders = await asyncio.to_thread(source.folders)
        if override and len(folders) == 1:
            f = folders[0]
            plans = [plan_folder(override, set(), "/")]
            plans[0].name = f.name
        else:
            plans = plan_folders([(f.name, f.flags, f.delimiter) for f in folders])
        counts = {f.name: f.count for f in folders}
        async with self.sessionmaker() as db:
            for i, p in enumerate(plans):
                stmt = insert(ImportFolder).values(
                    job_id=self.job_id,
                    name=p.name,
                    kind=p.kind,
                    target=p.target,
                    position=i,
                    source_count=counts.get(p.name),
                    validity=0,
                    last_uid=0,
                    imported=0,
                    linked=0,
                    skipped=0,
                    failed=0,
                )
                await db.execute(
                    stmt.on_conflict_do_update(
                        index_elements=["job_id", "name"],
                        set_={
                            "kind": p.kind,
                            "target": p.target,
                            "position": i,
                            "source_count": counts.get(p.name),
                        },
                    )
                )
            await db.commit()
        targets = Targets(self.jmap, self.jmap_account)
        await targets.load()
        for plan in plans:
            if plan.kind == "skip":
                continue
            await self._folder(source, plan, targets)

    async def _check_cancel(self, db: AsyncSession) -> None:
        cancel = await db.scalar(
            select(ImportJob.cancel_requested).where(ImportJob.id == self.job_id)
        )
        if cancel:
            raise Cancelled

    async def _folder(self, source: Source, plan: FolderPlan, targets: Targets) -> None:
        validity, count = await asyncio.to_thread(source.open, plan.name)
        if count == 0:
            return  # nothing in it (some servers refuse to search an empty folder)
        async with self.sessionmaker() as db:
            row = await db.get(ImportFolder, (self.job_id, plan.name))
            assert row is not None
            if row.validity != validity:
                # The source renumbered this folder: read it all again. Nothing is stored
                # twice, because every message is matched first.
                row.validity, row.last_uid, row.retry_uids = validity, 0, []
                await db.commit()
            last = row.last_uid
        uids = await asyncio.to_thread(source.uids_after, last)
        async with self.sessionmaker() as db:
            row = await db.get(ImportFolder, (self.job_id, plan.name))
            retry = sorted(set(row.retry_uids or [])) if row is not None else []
        if not uids and not retry:
            return
        mailbox_id = await targets.resolve(plan)
        role = plan.target if plan.kind == "role" else None
        # Messages that failed last time come first.
        for i in range(0, len(retry), BATCH):
            chunk = retry[i : i + BATCH]
            async with self.sessionmaker() as db:
                await self._check_cancel(db)
                headers = await asyncio.to_thread(source.headers, chunk)
                stats, failed = await self._batch(db, source, plan, headers, mailbox_id, role)
                gone = len(chunk) - len(headers)  # deleted at the source since
                await db.execute(
                    update(ImportFolder)
                    .where(ImportFolder.job_id == self.job_id, ImportFolder.name == plan.name)
                    .values(
                        imported=ImportFolder.imported + stats["imported"],
                        linked=ImportFolder.linked + stats["linked"],
                        skipped=ImportFolder.skipped + stats["skipped"] + gone,
                        failed=func.greatest(ImportFolder.failed - len(chunk) + len(failed), 0),
                        retry_uids=sorted(set(retry[i + BATCH :]) | set(failed)),
                    )
                )
                await db.commit()
        done = 0
        for i in range(0, len(uids), BATCH):
            chunk = uids[i : i + BATCH]
            async with self.sessionmaker() as db:
                await self._check_cancel(db)
                headers = await asyncio.to_thread(source.headers, chunk)
                stats, failed = await self._batch(db, source, plan, headers, mailbox_id, role)
                await db.execute(
                    update(ImportFolder)
                    .where(ImportFolder.job_id == self.job_id, ImportFolder.name == plan.name)
                    .values(
                        last_uid=max(chunk),
                        imported=ImportFolder.imported + stats["imported"],
                        linked=ImportFolder.linked + stats["linked"],
                        skipped=ImportFolder.skipped + stats["skipped"],
                        failed=ImportFolder.failed + stats["failed"],
                        retry_uids=func.array_cat(
                            ImportFolder.retry_uids, cast(failed, ARRAY(BigInteger))
                        ),
                    )
                )
                await db.execute(
                    update(ImportJob)
                    .where(ImportJob.id == self.job_id)
                    .values(heartbeat_at=utcnow())
                )
                await db.commit()
            done += len(chunk)
            if self.progress:
                self.progress(plan.name, done, len(uids))

    async def _existing(self, db: AsyncSession, keys_: list[str]) -> dict[str, str]:
        """Message key → JMAP email id, for messages already in the mailbox."""
        if not keys_:
            return {}
        found = {
            k: j
            for k, j in (
                await db.execute(
                    select(ImportSeen.key, ImportSeen.email_jmap_id).where(
                        ImportSeen.account_id == self.account_id, ImportSeen.key.in_(keys_)
                    )
                )
            ).all()
        }
        mids = [k[4:] for k in keys_ if k.startswith("mid:") and k not in found]
        if mids:
            rows = await db.execute(
                text(
                    """
                    SELECT DISTINCT ON (lower(message_id_header))
                           lower(message_id_header) AS mid, jmap_id
                    FROM message
                    WHERE account_id = :a AND lower(message_id_header) = ANY(:mids)
                    ORDER BY lower(message_id_header), received_at
                    """
                ),
                {"a": self.account_id, "mids": mids},
            )
            for mid, jmap_id in rows.all():
                found["mid:" + mid] = jmap_id
        return found

    async def _problem(self, db: AsyncSession, folder: str, uid: int, error: str) -> None:
        job = await db.get(ImportJob, self.job_id)
        if job is None:
            return
        job.problems = [
            *job.problems[-(MAX_PROBLEMS - 1) :],
            {"folder": folder, "uid": uid, "error": error[:300]},
        ]

    async def _batch(
        self,
        db: AsyncSession,
        source: Source,
        plan: FolderPlan,
        headers: list[Header],
        mailbox_id: str,
        role: str | None,
    ) -> tuple[dict[str, int], list[int]]:
        """Store or label one batch. Returns the counts, and the UIDs that failed."""
        stats = {"imported": 0, "linked": 0, "skipped": 0, "failed": 0}
        failed_uids: list[int] = []
        link_info: dict[str, tuple[int, str]] = {}  # JMAP id -> (UID, message key)
        by_key = {message_key(h.message_id): h for h in headers if h.message_id and not h.deleted}
        existing = await self._existing(db, list(by_key))
        links: dict[str, dict[str, bool]] = {}
        fetch: list[Header] = []
        claimed: set[str] = set()
        for h in sorted(headers, key=lambda x: x.uid):
            if h.deleted:
                stats["skipped"] += 1
                continue
            if h.size > MAX_MESSAGE:
                stats["failed"] += 1  # not retried: it won't get smaller
                await self._problem(db, plan.name, h.uid, f"Too large ({h.size:,} bytes)")
                continue
            key = message_key(h.message_id) if h.message_id else None
            if key and key in existing:
                if plan.kind == "all":
                    stats["skipped"] += 1
                else:
                    links[existing[key]] = {f"mailboxIds/{mailbox_id}": True}
                    link_info[existing[key]] = (h.uid, key)
                    stats["linked"] += 1
                continue
            if key and key in claimed:  # the same message twice in one folder
                stats["skipped"] += 1
                continue
            if key:
                claimed.add(key)
            fetch.append(h)

        raw = await asyncio.to_thread(source.raw, [h.uid for h in fetch]) if fetch else {}
        imports: dict[str, dict[str, Any]] = {}
        pending: dict[str, tuple[str, Header]] = {}
        no_id_keys = [
            message_key(None, raw[h.uid]) for h in fetch if not h.message_id and h.uid in raw
        ]
        existing.update(await self._existing(db, no_id_keys))
        for h in fetch:
            data = raw.get(h.uid)
            if data is None:
                stats["failed"] += 1
                failed_uids.append(h.uid)
                await self._problem(db, plan.name, h.uid, "The server didn't return it")
                continue
            key = message_key(h.message_id, data)
            if not h.message_id and key in existing:
                if plan.kind != "all":
                    links[existing[key]] = {f"mailboxIds/{mailbox_id}": True}
                    link_info[existing[key]] = (h.uid, key)
                    stats["linked"] += 1
                else:
                    stats["skipped"] += 1
                continue
            try:
                blob = await self.jmap.upload(self.jmap_account, data, "message/rfc822")
            except Exception as e:
                stats["failed"] += 1
                failed_uids.append(h.uid)
                await self._problem(db, plan.name, h.uid, f"Upload failed: {e}")
                continue
            cid = f"u{h.uid}"
            entry: dict[str, Any] = {
                "blobId": blob["blobId"],
                "mailboxIds": {mailbox_id: True},
                "keywords": keywords(h.flags, role),
            }
            if h.received:
                entry["receivedAt"] = h.received.strftime("%Y-%m-%dT%H:%M:%SZ")
            imports[cid] = entry
            pending[cid] = (key, h)

        if imports:
            try:
                result = await self.jmap.call(
                    "Email/import", {"accountId": self.jmap_account, "emails": imports}
                )
            except JmapError as e:
                for _cid, (_key, h) in pending.items():
                    stats["failed"] += 1
                    failed_uids.append(h.uid)
                    await self._problem(db, plan.name, h.uid, f"Not stored: {e}")
                result = {}
            created = result.get("created") or {}
            for cid, (key, h) in pending.items():
                made = created.get(cid)
                if made:
                    await db.execute(
                        insert(ImportSeen)
                        .values(account_id=self.account_id, key=key, email_jmap_id=made["id"])
                        .on_conflict_do_nothing()
                    )
                    stats["imported"] += 1
                elif result:
                    problem = (result.get("notCreated") or {}).get(cid) or {}
                    stats["failed"] += 1
                    failed_uids.append(h.uid)
                    await self._problem(
                        db,
                        plan.name,
                        h.uid,
                        f"Not stored: {problem.get('description') or problem.get('type')}",
                    )
        if links:
            again: dict[str, dict[str, bool]] = {}
            again_info: dict[str, tuple[int, str]] = {}
            result = await self.jmap.call(
                "Email/set", {"accountId": self.jmap_account, "update": links}
            )
            for jmap_id, problem in (result.get("notUpdated") or {}).items():
                uid, key = link_info.get(jmap_id, (0, ""))
                if problem.get("type") == "notFound":
                    # The mail server changes a message's id when it moves it to another
                    # conversation; find it again by its Message-ID.
                    current = await self._refind(db, key, jmap_id)
                    if current:
                        again[current] = links[jmap_id]
                        again_info[current] = (uid, key)
                        continue
                stats["linked"] -= 1
                stats["failed"] += 1
                if uid:
                    failed_uids.append(uid)
                await self._problem(db, plan.name, uid, f"Couldn't label: {_why(problem)}")
            if again:
                result = await self.jmap.call(
                    "Email/set", {"accountId": self.jmap_account, "update": again}
                )
                for jmap_id, problem in (result.get("notUpdated") or {}).items():
                    uid, _ = again_info.get(jmap_id, (0, ""))
                    stats["linked"] -= 1
                    stats["failed"] += 1
                    if uid:
                        failed_uids.append(uid)
                    await self._problem(db, plan.name, uid, f"Couldn't label: {_why(problem)}")
        return stats, failed_uids

    async def _refind(self, db: AsyncSession, key: str, stale: str) -> str | None:
        """The current id of a stored message whose id changed, by its Message-ID."""
        if not key.startswith("mid:"):
            return None
        mid = key[4:]
        current: str | None = await db.scalar(
            text(
                """
                SELECT jmap_id FROM message
                WHERE account_id = :a AND lower(message_id_header) = :mid AND jmap_id <> :stale
                ORDER BY received_at LIMIT 1
                """
            ),
            {"a": self.account_id, "mid": mid, "stale": stale},
        )
        if current is None:  # not indexed yet: ask the mail server
            found = await self.jmap.call(
                "Email/query",
                {
                    "accountId": self.jmap_account,
                    "filter": {"header": ["Message-ID", mid]},
                    "limit": 1,
                },
            )
            ids = [i for i in found.get("ids") or [] if i != stale]
            current = ids[0] if ids else None
        if current:
            await db.execute(
                update(ImportSeen)
                .where(ImportSeen.account_id == self.account_id, ImportSeen.key == key)
                .values(email_jmap_id=current)
            )
        return current


def _why(problem: dict[str, Any]) -> str:
    return str(problem.get("description") or problem.get("type") or "unknown error")


async def run_job(
    jmap: JmapClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    job_id: uuid.UUID,
    progress: Progress | None = None,
    source: Source | None = None,
) -> str:
    """Run (or resume) one import. Returns its final status."""
    async with sessionmaker() as db:
        job = await db.get(ImportJob, job_id)
        if job is None:
            return "missing"
        job.status, job.error = "running", None
        job.started_at = job.heartbeat_at = utcnow()
        job.finished_at = None
        await db.commit()
        try:
            source = source or await build_source(db, settings, job)
        except SourceError as e:
            job.status, job.error, job.finished_at = "failed", str(e), utcnow()
            await db.commit()
            return job.status
    status, error = "done", None
    try:
        await Importer(jmap, sessionmaker, job_id, progress).run(source)
    except Cancelled:
        status = "cancelled"
    except SourceError as e:
        status, error = "failed", str(e)
    except Exception as e:
        log.exception("Import %s failed", job_id)
        status, error = "failed", f"Unexpected error: {e}"
    finally:
        await asyncio.to_thread(source.close)
    async with sessionmaker() as db:
        await db.execute(
            update(ImportJob)
            .where(ImportJob.id == job_id)
            .values(
                status=status,
                error=error,
                finished_at=utcnow(),
                cancel_requested=False,
            )
        )
        await db.commit()
    log.info("Import %s finished: %s", job_id, status)
    return status


async def claim_job(sessionmaker: async_sessionmaker[AsyncSession]) -> uuid.UUID | None:
    """Take the oldest queued import, or one whose worker stopped. None if there's none."""
    async with sessionmaker() as db:
        job_id = await db.scalar(
            text(
                """
                UPDATE import_job SET status = 'running', heartbeat_at = now()
                WHERE id = (
                  SELECT id FROM import_job
                  WHERE status = 'queued'
                     OR (status = 'running'
                         AND heartbeat_at < now() - make_interval(secs => :stale))
                  ORDER BY created_at
                  LIMIT 1
                  FOR UPDATE SKIP LOCKED
                )
                RETURNING id
                """
            ),
            {"stale": STALE.total_seconds()},
        )
        await db.commit()
    return job_id if isinstance(job_id, uuid.UUID) else None


async def totals(db: AsyncSession, job_id: uuid.UUID) -> dict[str, int]:
    row = (
        await db.execute(
            select(
                func.coalesce(func.sum(ImportFolder.imported), 0),
                func.coalesce(func.sum(ImportFolder.linked), 0),
                func.coalesce(func.sum(ImportFolder.skipped), 0),
                func.coalesce(func.sum(ImportFolder.failed), 0),
            ).where(ImportFolder.job_id == job_id)
        )
    ).one()
    return {"imported": row[0], "linked": row[1], "skipped": row[2], "failed": row[3]}


__all__ = ["claim_job", "normalise_message_id", "run_job", "totals"]
