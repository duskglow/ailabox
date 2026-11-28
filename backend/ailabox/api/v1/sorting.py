"""Sorting mail you already have: passes over existing mail, and reviewing what they
suggest in groups (same label, same sender) rather than one message at a time.

See ailabox/ai/backlog.py for the pass itself.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text, update

from ailabox.ai import backlog
from ailabox.ai.classify import MIN_EXAMPLES, _labels
from ailabox.api.v1.mail import Address, Jmap, Linked, WritePrincipal, linked_account
from ailabox.api.v1.suggestions import RuleHint
from ailabox.auth.sessions import DB, AppSettings
from ailabox.db import engine as db_engine
from ailabox.db.models import Mailbox, Message, Rule, SortRun, Suggestion, utcnow
from ailabox.jmap.client import JmapError
from ailabox.mail.service import MailError, apply_action

router = APIRouter(prefix="/sorting", tags=["suggestions"])

# Suggestions from these are grouped by address; from anywhere else, by domain.
SHARED_DOMAINS = [
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "hotmail.com", "outlook.com",
    "live.com", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me",
    "protonmail.com", "pm.me", "gmx.com", "gmx.de", "gmx.net", "web.de", "mail.com",
    "fastmail.com", "zoho.com", "yandex.com", "yandex.ru", "qq.com", "163.com",
]  # fmt: skip
ACCEPT_CHUNK = 1000  # messages labelled per request; the client repeats for more
LLM_SECONDS_PER_MESSAGE = 2.0  # for estimates only
RULE_HINT_AFTER = 3

Scope = Literal["inbox", "unlabelled"]


class EstimateOut(BaseModel):
    messages: int = Field(description="Messages a pass would look at.")
    embedded: int = Field(description="Of those, how many the indexer has embedded so far.")
    labels_ready: int = Field(description=f"Labels with at least {MIN_EXAMPLES} messages.")
    labels: int
    embeddings: bool = Field(description="An embedding model is configured.")
    llm: bool = Field(
        description="The language model can be used: one is configured and "
        "ai.llm_classification allows sending it mail."
    )
    llm_hours: float = Field(description="Rough extra time if the language model is used.")


class RunIn(BaseModel):
    scope: Scope = "inbox"
    since_days: int | None = Field(None, ge=1, le=36500, description="Null: all mail.")
    use_llm: bool = False


class RunOut(BaseModel):
    id: uuid.UUID
    scope: Scope
    since: datetime | None
    use_llm: bool
    status: Literal["running", "done", "cancelled"]
    waiting: bool = Field(description="Waiting for the indexer to embed the next mail.")
    total: int
    processed: int
    suggested: int
    created_at: datetime
    finished_at: datetime | None


class SampleOut(BaseModel):
    message_id: uuid.UUID
    thread_id: str
    subject: str
    from_: list[Address] = Field(alias="from")
    received_at: datetime
    confidence: float

    model_config = {"populate_by_name": True}


class GroupOut(BaseModel):
    mailbox_id: uuid.UUID
    label: str
    sender: str = Field(description="A domain (example.com) or, for shared domains, an address.")
    count: int
    min_confidence: float
    avg_confidence: float
    newest: datetime
    samples: list[SampleOut]


class GroupsOut(BaseModel):
    pending: int = Field(description="Pending suggestions at this confidence or above.")
    groups: list[GroupOut]


class DecideIn(BaseModel):
    mailbox_id: uuid.UUID
    sender: str = Field(min_length=1, max_length=320)
    decision: Literal["accept", "reject"]
    min_confidence: float = Field(0.5, ge=0, le=1)


class DecideOut(BaseModel):
    changed: int
    remaining: int = Field(description="Still pending in this group: accept again for more.")
    rule_hint: RuleHint | None


def _run_out(r: SortRun) -> RunOut:
    return RunOut(
        id=r.id,
        scope=r.scope,
        since=r.since,
        use_llm=r.use_llm,
        status=r.status,
        waiting=r.waiting,
        total=r.total,
        processed=r.processed,
        suggested=r.suggested,
        created_at=r.created_at,
        finished_at=r.finished_at,
    )


def _since(days: int | None) -> datetime | None:
    return utcnow() - timedelta(days=days) if days else None


def _llm_allowed(settings: AppSettings) -> bool:
    return settings.ai.llm_provider != "none" and settings.ai.llm_classification


@router.get("/estimate", response_model=EstimateOut)
async def estimate(
    account: Linked,
    db: DB,
    settings: AppSettings,
    scope: Scope = "inbox",
    since_days: Annotated[int | None, Query(ge=1, le=36500)] = None,
) -> EstimateOut:
    """What a pass with these settings would look at."""
    model = settings.ai.embedding_model if settings.ai.embedding_provider != "none" else None
    s = await backlog.scope_for(db, account.id, scope == "inbox", _since(since_days))
    total, embedded = await backlog.count_candidates(db, s, model)
    labels = await _labels(db, account.id)
    return EstimateOut(
        messages=total,
        embedded=embedded,
        labels_ready=sum(1 for lb in labels if lb.suggest and lb.examples >= MIN_EXAMPLES),
        labels=len(labels),
        embeddings=model is not None,
        llm=_llm_allowed(settings),
        llm_hours=round(total * LLM_SECONDS_PER_MESSAGE / 3600, 1),
    )


@router.post("/runs", response_model=RunOut, status_code=status.HTTP_201_CREATED)
async def start_run(
    body: RunIn, principal: WritePrincipal, db: DB, settings: AppSettings
) -> RunOut:
    """Start a pass over existing mail. A pass already running is stopped."""
    account = await linked_account(principal, db)
    if settings.ai.embedding_provider == "none":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Sorting existing mail needs an embedding model; see the AI settings guide.",
        )
    if body.use_llm and not _llm_allowed(settings):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="The language model isn't set up for sorting mail (ai.llm_classification).",
        )
    await db.execute(
        update(SortRun)
        .where(SortRun.account_id == account.id, SortRun.status == "running")
        .values(status="cancelled", finished_at=utcnow())
    )
    since = _since(body.since_days)
    s = await backlog.scope_for(db, account.id, body.scope == "inbox", since)
    total, _ = await backlog.count_candidates(db, s, settings.ai.embedding_model)
    run = SortRun(
        account_id=account.id,
        scope=body.scope,
        since=since,
        use_llm=body.use_llm,
        status="running",
        total=total,
        processed=0,
        suggested=0,
        waiting=False,
    )
    db.add(run)
    await db.commit()
    return _run_out(run)


@router.get("/runs/current", response_model=RunOut | None)
async def get_current(account: Linked, db: DB) -> RunOut | None:
    """The latest pass, running or finished."""
    run = await backlog.current_run(db, account.id)
    return _run_out(run) if run else None


@router.post("/runs/{run_id}/cancel", response_model=RunOut)
async def cancel_run(run_id: uuid.UUID, principal: WritePrincipal, db: DB) -> RunOut:
    """Stop a pass. Its suggestions so far stay."""
    account = await linked_account(principal, db)
    run = await db.get(SortRun, run_id)
    if run is None or run.account_id != account.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such pass.")
    if run.status == "running":
        run.status, run.finished_at = "cancelled", utcnow()
        await db.commit()
    return _run_out(run)


_GROUPED = """
    WITH p AS (
      SELECT s.id, s.mailbox_id, s.confidence, s.message_id, m.thread_jmap_id, m.subject,
             m."from" AS from_, m.received_at,
             lower(coalesce(m."from"->0->>'email', '')) AS email
      FROM suggestion s JOIN message m ON m.id = s.message_id
      WHERE s.account_id = :a AND s.status = 'pending' AND s.confidence >= :minc
    ), k AS (
      SELECT p.*,
             CASE WHEN split_part(email, '@', 2) = ANY(CAST(:shared AS text[]))
                       OR split_part(email, '@', 2) = ''
                  THEN email ELSE split_part(email, '@', 2) END AS sender
      FROM p
    )
"""


def _group_params(account_id: uuid.UUID, min_confidence: float) -> dict[str, Any]:
    return {"a": account_id, "minc": min_confidence, "shared": SHARED_DOMAINS}


@router.get("/groups", response_model=GroupsOut)
async def groups(
    account: Linked,
    db: DB,
    min_confidence: Annotated[float, Query(ge=0, le=1)] = 0.5,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> GroupsOut:
    """Pending suggestions grouped by label and sender, biggest groups first."""
    params = _group_params(account.id, min_confidence)
    rows = (
        await db.execute(
            text(
                _GROUPED  # noqa: S608 - fixed SQL pieces; values are bound
                + """
                SELECT mailbox_id, sender, count(*) AS n, min(confidence) AS min_c,
                       avg(confidence) AS avg_c, max(received_at) AS newest,
                       (array_agg(jsonb_build_object(
                           'message_id', message_id, 'thread_id', thread_jmap_id,
                           'subject', subject, 'from', from_, 'received_at', received_at,
                           'confidence', confidence) ORDER BY received_at DESC))[1:3] AS samples
                FROM k GROUP BY mailbox_id, sender
                ORDER BY n DESC, sender LIMIT :limit
                """
            ),
            {**params, "limit": limit},
        )
    ).all()
    pending = await db.scalar(
        select(func.count())
        .select_from(Suggestion)
        .where(
            Suggestion.account_id == account.id,
            Suggestion.status == "pending",
            Suggestion.confidence >= min_confidence,
        )
    )
    names = dict(
        (
            await db.execute(
                select(Mailbox.id, Mailbox.name).where(Mailbox.account_id == account.id)
            )
        ).all()
    )
    return GroupsOut(
        pending=pending or 0,
        groups=[
            GroupOut(
                mailbox_id=r.mailbox_id,
                label=names.get(r.mailbox_id, ""),
                sender=r.sender,
                count=r.n,
                min_confidence=round(r.min_c, 3),
                avg_confidence=round(float(r.avg_c), 3),
                newest=r.newest,
                samples=[
                    SampleOut(
                        message_id=s["message_id"],
                        thread_id=s["thread_id"],
                        subject=s["subject"],
                        **{"from": [Address(**a) for a in s["from"] or []]},
                        received_at=s["received_at"],
                        confidence=s["confidence"],
                    )
                    for s in r.samples or []
                ],
            )
            for r in rows
        ],
    )


async def _group_members(
    db: DB, account_id: uuid.UUID, body: DecideIn, limit: int | None
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(suggestion id, message id) for the pending suggestions in one group."""
    rows = (
        await db.execute(
            text(
                _GROUPED  # noqa: S608 - fixed SQL pieces; values are bound
                + "SELECT id, message_id FROM k WHERE mailbox_id = :mb AND sender = :sender "
                "ORDER BY received_at DESC" + (" LIMIT :n" if limit else "")
            ),
            {
                **_group_params(account_id, body.min_confidence),
                "mb": body.mailbox_id,
                "sender": body.sender.lower(),
                "n": limit,
            },
        )
    ).all()
    return [(r.id, r.message_id) for r in rows]


async def _rule_hint(
    db: DB, account_id: uuid.UUID, mailbox_id: uuid.UUID, sender: str
) -> RuleHint | None:
    query = f"from:{sender}"
    accepted = await db.scalar(
        text(
            """
            SELECT count(*) FROM suggestion s JOIN message m ON m.id = s.message_id
            WHERE s.account_id = :a AND s.mailbox_id = :mb AND s.status IN ('accepted', 'auto')
              AND (lower(m."from"->0->>'email') = :sender
                   OR lower(split_part(m."from"->0->>'email', '@', 2)) = :sender)
            """
        ),
        {"a": account_id, "mb": mailbox_id, "sender": sender},
    )
    if (accepted or 0) < RULE_HINT_AFTER:
        return None
    exists = await db.scalar(
        select(func.count())
        .select_from(Rule)
        .where(Rule.account_id == account_id, Rule.query.ilike(f"%{query}%"))
    )
    if exists:
        return None
    label = await db.get(Mailbox, mailbox_id)
    return RuleHint(
        query=query,
        mailbox_id=mailbox_id,
        label=label.name if label else "",
        accepted=accepted or 0,
    )


@router.post("/groups/decide", response_model=DecideOut)
async def decide_group(body: DecideIn, principal: WritePrincipal, db: DB, jmap: Jmap) -> DecideOut:
    """Accept (label the messages) or reject every pending suggestion in a group.

    Accepting labels at most a thousand messages per request; ``remaining`` says how
    many are left, and the client asks again.
    """
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    sender = body.sender.lower()
    members = await _group_members(
        db, account.id, body, ACCEPT_CHUNK if body.decision == "accept" else None
    )
    if not members:
        return DecideOut(changed=0, remaining=0, rule_hint=None)
    ids = [s for s, _ in members]
    if body.decision == "accept":
        messages = list(
            await db.scalars(select(Message).where(Message.id.in_([m for _, m in members])))
        )
        try:
            await apply_action(
                db, db_engine.session_factory(), jmap, account.id, account.jmap_account_id,
                messages, "add_label", body.mailbox_id,
            )  # fmt: skip
        except MailError as e:
            raise HTTPException(e.status, detail=str(e)) from e
        except JmapError as e:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, detail=f"Mail server error: {e}"
            ) from e
    await db.execute(
        update(Suggestion)
        .where(Suggestion.id.in_(ids))
        .values(status="accepted" if body.decision == "accept" else "rejected", decided_at=utcnow())
    )
    await db.commit()
    remaining = len(await _group_members(db, account.id, body, None))
    hint = (
        await _rule_hint(db, account.id, body.mailbox_id, sender)
        if body.decision == "accept"
        else None
    )
    return DecideOut(changed=len(ids), remaining=remaining, rule_hint=hint)
