"""Sorting mail you already have: a pass that suggests labels for existing mail.

New mail gets suggestions as it arrives (ailabox/ai/classify.py). A *sort run* does the
same for mail that's already here, such as an imported archive: it walks the mail
newest first, in batches, and suggests a label for each message that has none, by
comparing it with mail you've already labelled. Optionally it asks the language model
when similar mail doesn't settle it.

A run never files anything by itself, even for labels set to apply automatically: a
backlog is reviewed in groups (same label, same sender) and accepted or rejected a group
at a time (ailabox/api/v1/sorting.py).

The pass trails the indexer: it waits for the mail it reaches next to be embedded. It
remembers where it got to, so it carries on after a restart.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ailabox.ai.classify import (
    LLM_CONFIDENCE_CAP,
    NEEDS_REPLY,
    SUGGEST_AT,
    Candidate,
    LabelInfo,
    _labels,
    _llm,
    _similar,
)
from ailabox.ai.providers import LLM, AIError, Embedder
from ailabox.db.models import Account, Mailbox, Message, MessageText, SortRun, Suggestion, utcnow

log = logging.getLogger(__name__)

BATCH = 50
# Only fairly recent mail is checked for needing a reply: flagging years-old mail is noise.
NEEDS_REPLY_DAYS = 14
# Mail in these mailboxes is never sorted.
SKIPPED_ROLES = ("sent", "drafts", "trash", "junk")


@dataclass
class Scope:
    account_id: uuid.UUID
    inbox_only: bool
    since: datetime | None
    label_jmap_ids: list[str]
    skipped_jmap_ids: list[str]
    inbox_jmap_id: str | None


async def scope_for(
    db: AsyncSession, account_id: uuid.UUID, inbox_only: bool, since: datetime | None
) -> Scope:
    boxes = (
        await db.execute(
            select(Mailbox.jmap_id, Mailbox.role).where(Mailbox.account_id == account_id)
        )
    ).all()
    return Scope(
        account_id=account_id,
        inbox_only=inbox_only,
        since=since,
        label_jmap_ids=[j for j, role in boxes if role is None],
        skipped_jmap_ids=[j for j, role in boxes if role in SKIPPED_ROLES],
        inbox_jmap_id=next((j for j, role in boxes if role == "inbox"), None),
    )


_CANDIDATES = """
    FROM message m
    WHERE m.account_id = :a
      AND NOT m.is_draft
      AND NOT (m.mailbox_ids && CAST(:labels AS varchar[]))
      AND NOT (m.mailbox_ids && CAST(:skipped AS varchar[]))
      AND (NOT :inbox_only OR CAST(:inbox AS varchar) = ANY(m.mailbox_ids))
      AND (CAST(:since AS timestamptz) IS NULL OR m.received_at >= CAST(:since AS timestamptz))
      AND NOT EXISTS (SELECT 1 FROM suggestion s WHERE s.message_id = m.id)
"""


def _params(scope: Scope) -> dict[str, Any]:
    return {
        "a": scope.account_id,
        "labels": scope.label_jmap_ids,
        "skipped": scope.skipped_jmap_ids,
        "inbox_only": scope.inbox_only,
        "inbox": scope.inbox_jmap_id or "",
        "since": scope.since,
    }


async def count_candidates(db: AsyncSession, scope: Scope, model: str | None) -> tuple[int, int]:
    """How many messages a pass would look at, and how many of them are embedded yet."""
    row = (
        await db.execute(
            text(
                "SELECT count(*) AS total, "
                "count(*) FILTER (WHERE m.embedded_model = :model) AS embedded" + _CANDIDATES
            ),
            {**_params(scope), "model": model or ""},
        )
    ).one()
    return int(row.total), int(row.embedded)


async def _next_batch(db: AsyncSession, scope: Scope, run: SortRun) -> list[Message]:
    cursor = ""
    params = _params(scope)
    if run.cursor_received_at is not None and run.cursor_id is not None:
        cursor = "AND (m.received_at, m.id) < (:cr, :cid)"
        params |= {"cr": run.cursor_received_at, "cid": run.cursor_id}
    ids = (
        await db.scalars(
            text(
                "SELECT m.id"
                + _CANDIDATES
                + cursor
                + " ORDER BY m.received_at DESC, m.id DESC LIMIT :n"
            ),
            {**params, "n": BATCH},
        )
    ).all()
    if not ids:
        return []
    rows = {m.id: m for m in await db.scalars(select(Message).where(Message.id.in_(ids)))}
    return [rows[i] for i in ids if i in rows]


async def _embedding_pending(db: AsyncSession, account_id: uuid.UUID, model: str) -> bool:
    """Whether the indexer still has mail to embed (or to read the text of first)."""
    found = await db.scalar(
        text(
            """
            SELECT 1 FROM message m
            WHERE m.account_id = :a
              AND (m.text_indexed_at IS NULL
                   OR (m.embedded_model IS DISTINCT FROM :model
                       AND EXISTS (SELECT 1 FROM message_text t WHERE t.message_id = m.id)))
            LIMIT 1
            """
        ),
        {"a": account_id, "model": model},
    )
    return found is not None


async def _ask_llm(
    db: AsyncSession,
    llm: LLM,
    message: Message,
    labels: list[LabelInfo],
    want_label: bool,
    check_reply: bool,
) -> Candidate | None:
    body = await db.scalar(select(MessageText.text).where(MessageText.message_id == message.id))
    try:
        answer = await _llm(db, llm, message, body or message.preview, labels, want_label)
    except AIError as e:
        if e.retryable:
            raise  # the model is unavailable: the pass waits for it
        log.warning("Sorting: language model failed for %s: %s", message.id, e)
        return None
    if check_reply and answer.get("needs_reply") and not message.list_id:
        message.ai_tags = sorted({*message.ai_tags, NEEDS_REPLY})
        message.ai_note = str(answer.get("needs_reply_reason", ""))[:500]
    if not want_label:
        return None
    name = str(answer.get("label", "none")).strip().lower()
    match = next((lb for lb in labels if lb.name.lower() == name and lb.suggest), None)
    conf = min(float(answer.get("label_confidence") or 0), LLM_CONFIDENCE_CAP)
    if match is None or conf < SUGGEST_AT:
        return None
    return Candidate(match.id, round(conf, 3), "llm", str(answer.get("label_reason", ""))[:500])


async def current_run(db: AsyncSession, account_id: uuid.UUID) -> SortRun | None:
    run: SortRun | None = await db.scalar(
        select(SortRun)
        .where(SortRun.account_id == account_id)
        .order_by(SortRun.created_at.desc())
        .limit(1)
    )
    return run


async def run_step(
    sessionmaker: async_sessionmaker[AsyncSession],
    embedder: Embedder | None,
    llm: LLM | None,
    account_id: uuid.UUID,
) -> int:
    """Do one batch of the account's running sort run, if any. Returns messages looked at."""
    async with sessionmaker() as db:
        run = await current_run(db, account_id)
        if run is None or run.status != "running":
            return 0
        if embedder is None:
            run.status, run.finished_at = "cancelled", utcnow()
            await db.commit()
            return 0
        model = embedder.model
        scope = await scope_for(db, account_id, run.scope == "inbox", run.since)
        batch = await _next_batch(db, scope, run)
        if not batch:
            run.status, run.finished_at, run.waiting = "done", utcnow(), False
            await db.commit()
            return 0

        labels = await _labels(db, account_id)
        account = await db.get(Account, account_id)
        mine = (account.email_address or "").lower() if account else ""
        recent = utcnow() - timedelta(days=NEEDS_REPLY_DAYS)
        use_llm = run.use_llm and llm is not None
        now = utcnow()
        looked = suggested = 0
        paused = False  # waiting for the indexer or the model
        for message in batch:
            embedded = message.embedded_model == model
            if not embedded and await _embedding_pending(db, account_id, model):
                paused = True  # carry on once the indexer gets here
                break
            best: Candidate | None = None
            if embedded:
                found = await _similar(db, message, model, labels)
                if found and found[0].confidence >= SUGGEST_AT:
                    best = found[0]
            from_me = any(a.get("email", "").lower() == mine for a in message.from_)
            check_reply = (
                scope.inbox_jmap_id in message.mailbox_ids and message.received_at >= recent
            )
            if use_llm and llm is not None and not from_me and (best is None or check_reply):
                try:
                    answer = await _ask_llm(db, llm, message, labels, best is None, check_reply)
                except AIError as e:
                    log.info("Sorting waits for the language model: %s", e)
                    paused = True
                    break
                best = best or answer
            if best is not None:
                await db.execute(
                    insert(Suggestion)
                    .values(
                        id=uuid.uuid4(),
                        account_id=account_id,
                        message_id=message.id,
                        mailbox_id=best.mailbox_id,
                        confidence=best.confidence,
                        source=best.source,
                        reason=best.reason,
                        status="pending",
                        created_at=now,
                    )
                    .on_conflict_do_nothing()
                )
                suggested += 1
            run.cursor_received_at, run.cursor_id = message.received_at, message.id
            looked += 1
        run.waiting = paused
        run.processed += looked
        run.suggested += suggested
        await db.commit()
        return looked
