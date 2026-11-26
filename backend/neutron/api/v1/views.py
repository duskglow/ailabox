"""Saved views (named searches) and rules."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from neutron.api.v1.mail import Jmap, Linked, WritePrincipal, linked_account
from neutron.auth.sessions import DB, AppSettings
from neutron.db import engine as db_engine
from neutron.db.models import Message, Rule, RuleLog, SavedView
from neutron.jmap.client import JmapError
from neutron.mail.service import MailError
from neutron.rules.engine import RuleError, apply_now, validate_actions
from neutron.search.engine import count_matches

router = APIRouter(tags=["views and rules"])

MAX_VIEWS = 100
MAX_RULES = 500


# --- views -----------------------------------------------------------------------------


class ViewIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    query: str = Field(min_length=1, max_length=1000)
    sort: Literal["relevance", "date"] = "date"
    icon: str | None = Field(default=None, max_length=16)


class ViewPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    query: str | None = Field(default=None, min_length=1, max_length=1000)
    sort: Literal["relevance", "date"] | None = None
    icon: str | None = Field(default=None, max_length=16)


class ViewOut(BaseModel):
    id: uuid.UUID
    name: str
    query: str
    sort: str
    icon: str | None
    position: int
    unread: int = Field(description="Unread conversations matching the view.")


class ReorderIn(BaseModel):
    ids: list[uuid.UUID] = Field(max_length=1000)


async def _own_view(db: DB, account_id: uuid.UUID, view_id: uuid.UUID) -> SavedView:
    view = await db.get(SavedView, view_id)
    if view is None or view.account_id != account_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="View not found.")
    return view


async def _view_out(db: DB, view: SavedView, language: str) -> ViewOut:
    _, _, unread = await count_matches(db, view.account_id, view.query, language=language)
    return ViewOut(
        id=view.id,
        name=view.name,
        query=view.query,
        sort=view.sort,
        icon=view.icon,
        position=view.position,
        unread=unread,
    )


@router.get("/views", response_model=list[ViewOut])
async def list_views(account: Linked, db: DB, settings: AppSettings) -> list[ViewOut]:
    views = await db.scalars(
        select(SavedView)
        .where(SavedView.account_id == account.id)
        .order_by(SavedView.position, SavedView.created_at)
    )
    return [await _view_out(db, v, settings.search.language) for v in views]


@router.post("/views", response_model=ViewOut, status_code=status.HTTP_201_CREATED)
async def create_view(
    body: ViewIn, principal: WritePrincipal, db: DB, settings: AppSettings
) -> ViewOut:
    account = await linked_account(principal, db)
    count = await db.scalar(
        select(func.count()).select_from(SavedView).where(SavedView.account_id == account.id)
    )
    if (count or 0) >= MAX_VIEWS:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Too many views.")
    view = SavedView(
        account_id=account.id,
        name=body.name.strip(),
        query=body.query.strip(),
        sort=body.sort,
        icon=body.icon,
        position=count or 0,
    )
    db.add(view)
    await db.commit()
    return await _view_out(db, view, settings.search.language)


@router.patch("/views/{view_id}", response_model=ViewOut)
async def update_view(
    view_id: uuid.UUID, body: ViewPatch, principal: WritePrincipal, db: DB, settings: AppSettings
) -> ViewOut:
    account = await linked_account(principal, db)
    view = await _own_view(db, account.id, view_id)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(view, key, value.strip() if isinstance(value, str) and key != "icon" else value)
    await db.commit()
    return await _view_out(db, view, settings.search.language)


@router.delete("/views/{view_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_view(view_id: uuid.UUID, principal: WritePrincipal, db: DB) -> None:
    account = await linked_account(principal, db)
    await db.delete(await _own_view(db, account.id, view_id))
    await db.commit()


@router.post("/views/reorder", status_code=status.HTTP_204_NO_CONTENT)
async def reorder_views(body: ReorderIn, principal: WritePrincipal, db: DB) -> None:
    account = await linked_account(principal, db)
    for position, view_id in enumerate(body.ids):
        view = await _own_view(db, account.id, view_id)
        view.position = position
    await db.commit()


# --- rules -----------------------------------------------------------------------------


class RuleAction(BaseModel):
    type: Literal["add_label", "read", "star", "archive", "spam", "trash"]
    mailbox_id: uuid.UUID | None = Field(default=None, description="The label, for add_label.")


class RuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    query: str = Field(
        min_length=1, max_length=1000, description="Search that new mail must match."
    )
    actions: list[RuleAction] = Field(min_length=1, max_length=10)
    enabled: bool = True
    stop: bool = Field(default=False, description="Don't run later rules on mail this matches.")


class RulePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    query: str | None = Field(default=None, min_length=1, max_length=1000)
    actions: list[RuleAction] | None = Field(default=None, min_length=1, max_length=10)
    enabled: bool | None = None
    stop: bool | None = None


class RuleOut(BaseModel):
    id: uuid.UUID
    name: str
    query: str
    actions: list[RuleAction]
    enabled: bool
    stop: bool
    position: int
    match_count: int
    last_matched_at: datetime | None


class ApplyOut(BaseModel):
    changed: int
    capped: bool = Field(description="True if only the newest 10,000 matches were changed.")


class RuleLogOut(BaseModel):
    rule_id: uuid.UUID | None
    rule_name: str | None
    actions: list[RuleAction]
    created_at: datetime


def _rule_out(rule: Rule) -> RuleOut:
    return RuleOut(
        id=rule.id,
        name=rule.name,
        query=rule.query,
        actions=[RuleAction(**a) for a in rule.actions],
        enabled=rule.enabled,
        stop=rule.stop,
        position=rule.position,
        match_count=rule.match_count,
        last_matched_at=rule.last_matched_at,
    )


async def _own_rule(db: DB, account_id: uuid.UUID, rule_id: uuid.UUID) -> Rule:
    rule = await db.get(Rule, rule_id)
    if rule is None or rule.account_id != account_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Rule not found.")
    return rule


async def _actions(
    db: DB, account_id: uuid.UUID, actions: list[RuleAction]
) -> list[dict[str, Any]]:
    raw = [a.model_dump(mode="json", exclude_none=True) for a in actions]
    try:
        return await validate_actions(db, account_id, raw)
    except RuleError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e


@router.get("/rules", response_model=list[RuleOut])
async def list_rules(account: Linked, db: DB) -> list[RuleOut]:
    rules = await db.scalars(
        select(Rule).where(Rule.account_id == account.id).order_by(Rule.position, Rule.created_at)
    )
    return [_rule_out(r) for r in rules]


@router.post("/rules", response_model=RuleOut, status_code=status.HTTP_201_CREATED)
async def create_rule(body: RuleIn, principal: WritePrincipal, db: DB) -> RuleOut:
    """Create a rule. It runs on mail that arrives from now on."""
    account = await linked_account(principal, db)
    count = await db.scalar(
        select(func.count()).select_from(Rule).where(Rule.account_id == account.id)
    )
    if (count or 0) >= MAX_RULES:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Too many rules.")
    rule = Rule(
        account_id=account.id,
        name=body.name.strip(),
        query=body.query.strip(),
        actions=await _actions(db, account.id, body.actions),
        enabled=body.enabled,
        stop=body.stop,
        position=count or 0,
        match_count=0,
    )
    db.add(rule)
    await db.commit()
    return _rule_out(rule)


@router.patch("/rules/{rule_id}", response_model=RuleOut)
async def update_rule(
    rule_id: uuid.UUID, body: RulePatch, principal: WritePrincipal, db: DB
) -> RuleOut:
    account = await linked_account(principal, db)
    rule = await _own_rule(db, account.id, rule_id)
    data = body.model_dump(exclude_unset=True)
    if "actions" in data and body.actions is not None:
        rule.actions = await _actions(db, account.id, body.actions)
    for key in ("name", "query"):
        if data.get(key) is not None:
            setattr(rule, key, str(data[key]).strip())
    for key in ("enabled", "stop"):
        if data.get(key) is not None:
            setattr(rule, key, bool(data[key]))
    await db.commit()
    return _rule_out(rule)


@router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule(rule_id: uuid.UUID, principal: WritePrincipal, db: DB) -> None:
    account = await linked_account(principal, db)
    await db.delete(await _own_rule(db, account.id, rule_id))
    await db.commit()


@router.post("/rules/reorder", status_code=status.HTTP_204_NO_CONTENT)
async def reorder_rules(body: ReorderIn, principal: WritePrincipal, db: DB) -> None:
    """Set the order rules run in."""
    account = await linked_account(principal, db)
    for position, rule_id in enumerate(body.ids):
        rule = await _own_rule(db, account.id, rule_id)
        rule.position = position
    await db.commit()


@router.post("/rules/{rule_id}/apply", response_model=ApplyOut)
async def apply_rule_now(
    rule_id: uuid.UUID, principal: WritePrincipal, db: DB, jmap: Jmap, settings: AppSettings
) -> ApplyOut:
    """Apply a rule's actions to existing mail that matches it (newest 10,000)."""
    account = await linked_account(principal, db)
    rule = await _own_rule(db, account.id, rule_id)
    assert account.jmap_account_id
    try:
        changed, capped = await apply_now(
            db,
            db_engine.session_factory(),
            jmap,
            account.id,
            account.jmap_account_id,
            rule,
            settings.search.language,
        )
    except MailError as e:
        raise HTTPException(e.status, detail=str(e)) from e
    except JmapError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Mail server error: {e}") from e
    return ApplyOut(changed=changed, capped=capped)


@router.get("/messages/{message_id}/rules", response_model=list[RuleLogOut])
async def message_rule_log(message_id: uuid.UUID, account: Linked, db: DB) -> list[RuleLogOut]:
    """Which rules acted on a message, and what they did."""
    message = await db.get(Message, message_id)
    if message is None or message.account_id != account.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Message not found.")
    rows = await db.execute(
        select(RuleLog, Rule.name)
        .outerjoin(Rule, Rule.id == RuleLog.rule_id)
        .where(RuleLog.message_id == message_id)
        .order_by(RuleLog.created_at)
    )
    return [
        RuleLogOut(
            rule_id=entry.rule_id,
            rule_name=name,
            actions=[RuleAction(**a) for a in entry.actions],
            created_at=entry.created_at,
        )
        for entry, name in rows
    ]
