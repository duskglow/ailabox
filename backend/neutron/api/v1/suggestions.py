"""Label suggestions, per-label AI settings, and one-click unsubscribe."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text

from neutron.api.v1.mail import Address, Jmap, Linked, WritePrincipal, linked_account
from neutron.auth.sessions import DB
from neutron.db import engine as db_engine
from neutron.db.models import LabelSetting, Mailbox, Message, Rule, Suggestion, utcnow
from neutron.jmap.client import JmapError
from neutron.mail import proxy
from neutron.mail.service import MailError, apply_action, fetch_body

router = APIRouter(tags=["suggestions"])

RULE_HINT_AFTER = 3  # accepted suggestions from one sender domain before offering a rule


class SuggestionOut(BaseModel):
    id: uuid.UUID
    message_id: uuid.UUID
    thread_id: str
    subject: str
    from_: list[Address] = Field(alias="from")
    received_at: datetime
    mailbox_id: uuid.UUID
    label: str
    confidence: float
    source: str
    reason: str
    status: str

    model_config = {"populate_by_name": True}


class RuleHint(BaseModel):
    query: str
    mailbox_id: uuid.UUID
    label: str
    accepted: int


class DecisionOut(BaseModel):
    status: str
    rule_hint: RuleHint | None = Field(
        description="Offered when you've accepted this label for this sender several times."
    )


class LabelAIOut(BaseModel):
    mailbox_id: uuid.UUID
    label: str
    examples: int = Field(description="Messages with this label (suggestions need 3).")
    suggest: bool
    auto_apply_at: float | None
    accepted: int
    rejected: int
    auto: int


class LabelAIIn(BaseModel):
    suggest: bool = True
    auto_apply_at: float | None = Field(
        default=None,
        ge=0.5,
        le=1.0,
        description="Apply automatically at or above this confidence; null for never.",
    )


class UnsubscribeOut(BaseModel):
    done: bool
    status: int


async def _own_suggestion(db: DB, account_id: uuid.UUID, suggestion_id: uuid.UUID) -> Suggestion:
    s = await db.get(Suggestion, suggestion_id)
    if s is None or s.account_id != account_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Suggestion not found.")
    return s


@router.get("/suggestions", response_model=list[SuggestionOut])
async def list_suggestions(
    account: Linked,
    db: DB,
    state: Literal["pending", "accepted", "rejected", "auto"] = "pending",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[SuggestionOut]:
    rows = await db.execute(
        select(Suggestion, Message, Mailbox.name)
        .join(Message, Message.id == Suggestion.message_id)
        .join(Mailbox, Mailbox.id == Suggestion.mailbox_id)
        .where(Suggestion.account_id == account.id, Suggestion.status == state)
        .order_by(Message.received_at.desc())
        .limit(limit)
    )
    return [
        SuggestionOut(
            id=s.id,
            message_id=m.id,
            thread_id=m.thread_jmap_id,
            subject=m.subject,
            **{"from": [Address(**a) for a in m.from_]},
            received_at=m.received_at,
            mailbox_id=s.mailbox_id,
            label=name,
            confidence=s.confidence,
            source=s.source,
            reason=s.reason,
            status=s.status,
        )
        for s, m, name in rows
    ]


async def _rule_hint(db: DB, account_id: uuid.UUID, s: Suggestion) -> RuleHint | None:
    message = await db.get(Message, s.message_id)
    email = (message.from_[0].get("email") or "") if message and message.from_ else ""
    domain = email.rsplit("@", 1)[-1].lower() if "@" in email else ""
    if not domain:
        return None
    accepted = await db.scalar(
        text(
            """
            SELECT count(*) FROM suggestion s JOIN message m ON m.id = s.message_id
            WHERE s.account_id = :a AND s.mailbox_id = :mb AND s.status IN ('accepted', 'auto')
              AND lower(split_part(m."from"->0->>'email', '@', 2)) = :d
            """
        ),
        {"a": account_id, "mb": s.mailbox_id, "d": domain},
    )
    if (accepted or 0) < RULE_HINT_AFTER:
        return None
    query = f"from:{domain}"
    exists = await db.scalar(
        select(func.count())
        .select_from(Rule)
        .where(Rule.account_id == account_id, Rule.query.ilike(f"%{query}%"))
    )
    if exists:
        return None
    label = await db.get(Mailbox, s.mailbox_id)
    return RuleHint(
        query=query,
        mailbox_id=s.mailbox_id,
        label=label.name if label else "",
        accepted=accepted or 0,
    )


@router.post("/suggestions/{suggestion_id}/accept", response_model=DecisionOut)
async def accept(
    suggestion_id: uuid.UUID, principal: WritePrincipal, db: DB, jmap: Jmap
) -> DecisionOut:
    """Apply the suggested label (through the mail server)."""
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    s = await _own_suggestion(db, account.id, suggestion_id)
    message = await db.get(Message, s.message_id)
    if message is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Message not found.")
    try:
        await apply_action(
            db, db_engine.session_factory(), jmap, account.id, account.jmap_account_id,
            [message], "add_label", s.mailbox_id,
        )  # fmt: skip
    except MailError as e:
        raise HTTPException(e.status, detail=str(e)) from e
    except JmapError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Mail server error: {e}") from e
    s.status, s.decided_at = "accepted", utcnow()
    await db.commit()
    return DecisionOut(status=s.status, rule_hint=await _rule_hint(db, account.id, s))


@router.post("/suggestions/{suggestion_id}/reject", response_model=DecisionOut)
async def reject(suggestion_id: uuid.UUID, principal: WritePrincipal, db: DB) -> DecisionOut:
    account = await linked_account(principal, db)
    s = await _own_suggestion(db, account.id, suggestion_id)
    s.status, s.decided_at = "rejected", utcnow()
    await db.commit()
    return DecisionOut(status=s.status, rule_hint=None)


@router.get("/labels/ai", response_model=list[LabelAIOut])
async def label_ai_settings(account: Linked, db: DB) -> list[LabelAIOut]:
    """Each label's suggestion settings and how its suggestions have fared."""
    rows = await db.execute(
        text(
            """
            SELECT b.id, b.name,
                   (SELECT count(*) FROM message m
                    WHERE m.account_id = b.account_id
                      AND b.jmap_id = ANY(m.mailbox_ids)) AS examples,
                   coalesce(ls.suggest, true) AS suggest, ls.auto_apply_at,
                   count(*) FILTER (WHERE s.status = 'accepted') AS accepted,
                   count(*) FILTER (WHERE s.status = 'rejected') AS rejected,
                   count(*) FILTER (WHERE s.status = 'auto') AS auto
            FROM mailbox b
            LEFT JOIN label_setting ls ON ls.mailbox_id = b.id
            LEFT JOIN suggestion s ON s.mailbox_id = b.id
            WHERE b.account_id = :a AND b.role IS NULL
            GROUP BY b.id, b.name, ls.suggest, ls.auto_apply_at
            ORDER BY lower(b.name)
            """
        ),
        {"a": account.id},
    )
    return [
        LabelAIOut(
            mailbox_id=r.id,
            label=r.name,
            examples=r.examples,
            suggest=r.suggest,
            auto_apply_at=r.auto_apply_at,
            accepted=r.accepted,
            rejected=r.rejected,
            auto=r.auto,
        )
        for r in rows
    ]


@router.put("/labels/{mailbox_id}/ai", status_code=status.HTTP_204_NO_CONTENT)
async def set_label_ai(
    mailbox_id: uuid.UUID, body: LabelAIIn, principal: WritePrincipal, db: DB
) -> None:
    account = await linked_account(principal, db)
    label = await db.get(Mailbox, mailbox_id)
    if label is None or label.account_id != account.id or label.role is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Label not found.")
    setting = await db.get(LabelSetting, mailbox_id)
    if setting is None:
        setting = LabelSetting(mailbox_id=mailbox_id, account_id=account.id)
        db.add(setting)
    setting.suggest = body.suggest
    setting.auto_apply_at = body.auto_apply_at
    await db.commit()


@router.post("/messages/{message_id}/unsubscribe", response_model=UnsubscribeOut)
async def unsubscribe(
    message_id: uuid.UUID, principal: WritePrincipal, db: DB, jmap: Jmap
) -> UnsubscribeOut:
    """Unsubscribe from a mailing list with one request (RFC 8058), where supported."""
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    message = await db.get(Message, message_id)
    if message is None or message.account_id != account.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Message not found.")
    try:
        body = await fetch_body(jmap, message, account.jmap_account_id, load_remote=False)
    except (MailError, JmapError) as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=str(e)) from e
    header = body.headers.get("list-unsubscribe") or ""
    one_click = "one-click" in (body.headers.get("list-unsubscribe-post") or "").lower()
    url = next(
        (
            part.strip(" <>")
            for part in header.split(",")
            if part.strip(" <>").startswith("https://")
        ),
        None,
    )
    if not (one_click and url):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="This sender doesn't support one-click unsubscribe; use their link instead.",
        )
    try:
        code = await proxy.one_click_unsubscribe(url)
    except proxy.ProxyError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Unsubscribe failed: {e}") from e
    return UnsubscribeOut(done=200 <= code < 300, status=code)
