"""Search, index status, natural-language search and Ask mode."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select, text

from ailabox.ai.providers import (
    LLM,
    AIError,
    Embedder,
    embedder_from_settings,
    llm_from_settings,
)
from ailabox.api.v1.mail import Address, ConversationOut, Linked
from ailabox.auth.sessions import DB, AppSettings
from ailabox.config import AISettings, Settings
from ailabox.db.models import Mailbox
from ailabox.search import assist, engine
from ailabox.search.indexer import index_progress
from ailabox.search.query import build_mailboxes

router = APIRouter(tags=["search"])


_providers: dict[str, tuple[Embedder | None, LLM | None]] = {}


def _ai(ai: AISettings) -> tuple[Embedder | None, LLM | None]:
    """Providers are created once per distinct AI configuration."""
    secrets = f"{ai.api_key.get_secret_value()}|{ai.embedding_api_key.get_secret_value()}"
    key = ai.model_dump_json() + hashlib.sha256(secrets.encode()).hexdigest()
    if key not in _providers:
        _providers[key] = (embedder_from_settings(ai), llm_from_settings(ai))
    return _providers[key]


def _tuning(settings: Settings) -> engine.SemanticTuning:
    return engine.SemanticTuning(
        settings.search.semantic_max_distance, settings.search.semantic_margin
    )


def _embedder(ai: AISettings) -> Embedder | None:
    return _ai(ai)[0]


def _llm(ai: AISettings) -> LLM | None:
    return _ai(ai)[1]


class ChipOut(BaseModel):
    field: str | None
    value: str
    negated: bool


class SearchHit(ConversationOut):
    matched_message_id: uuid.UUID
    snippet: str | None = Field(
        description="Matching text, with matches between \\u0002 and \\u0003."
    )


class SearchPage(BaseModel):
    items: list[SearchHit]
    next_cursor: str | None
    chips: list[ChipOut]
    warnings: list[str]
    semantic: bool = Field(description="Whether semantic (meaning-based) matching was used.")


class SearchStatus(BaseModel):
    total: int
    text_indexed: int
    embedded: int
    embedding_model: str | None
    language_model: str | None
    language_model_is_cloud: bool


class InterpretIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


class InterpretOut(BaseModel):
    query: str
    explanation: str


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class AskSource(BaseModel):
    number: int
    message_id: uuid.UUID
    thread_id: str
    subject: str
    sender: str
    received_at: datetime


class AskOut(BaseModel):
    answer: str
    found: bool
    sources: list[AskSource]
    considered: int
    model: str
    sent_to_cloud: bool = Field(description="Whether message excerpts went to a cloud provider.")


_THREADS_SQL = text(
    """
    WITH t AS (
      SELECT thread_jmap_id,
             max(received_at) AS last_at,
             count(*) AS n,
             bool_or(NOT is_seen) AS unread,
             bool_or(is_flagged) AS flagged,
             bool_or(has_attachment) AS attach,
             array_agg(coalesce(nullif("from"->0->>'name', ''), "from"->0->>'email', '')
                       ORDER BY received_at) AS senders
      FROM message
      WHERE account_id = :a AND thread_jmap_id = ANY(:threads)
      GROUP BY thread_jmap_id
    )
    SELECT t.*, m.subject, m.preview, m."from" AS from_, m."to" AS to_,
           m.mailbox_ids AS boxes
    FROM t
    JOIN LATERAL (
      SELECT subject, preview, "from", "to", mailbox_ids
      FROM message
      WHERE account_id = :a AND thread_jmap_id = t.thread_jmap_id
      ORDER BY received_at DESC, id DESC
      LIMIT 1
    ) m ON true
    """
)


@router.get("/search", response_model=SearchPage)
async def search(
    account: Linked,
    db: DB,
    settings: AppSettings,
    q: Annotated[str, Query(max_length=1000)] = "",
    sort: Literal["relevance", "date"] = "relevance",
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> SearchPage:
    """Search with Ailabox's query language. See the docs for the syntax."""
    offset = 0
    if cursor:
        try:
            offset = max(0, int(cursor))
        except ValueError as e:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Bad cursor.") from e
    result = await engine.search(
        db,
        account.id,
        q,
        language=settings.search.language,
        embedder=_embedder(settings.ai),
        sort=sort,
        offset=offset,
        limit=limit,
        tuning=_tuning(settings),
    )
    boxes = {
        b.jmap_id: b.id
        for b in await db.scalars(select(Mailbox).where(Mailbox.account_id == account.id))
    }
    rows = {
        r.thread_jmap_id: r
        for r in await db.execute(
            _THREADS_SQL, {"a": account.id, "threads": [h.thread_id for h in result.hits]}
        )
    }
    items: list[SearchHit] = []
    for hit in result.hits:
        r = rows.get(hit.thread_id)
        if r is None:
            continue
        senders: list[str] = []
        for s in r.senders:
            if s and s not in senders:
                senders.append(s)
        items.append(
            SearchHit(
                thread_id=hit.thread_id,
                message_id=hit.message_id,
                matched_message_id=hit.message_id,
                subject=r.subject,
                preview=r.preview,
                senders=senders[-3:],
                **{"from": [Address(**a) for a in r.from_]},
                to=[Address(**a) for a in r.to_],
                received_at=r.last_at,
                count=r.n,
                unread=r.unread,
                flagged=r.flagged,
                has_attachment=r.attach,
                mailbox_ids=[boxes[j] for j in r.boxes if j in boxes],
                snippet=result.snippets.get(hit.message_id),
            )
        )
    return SearchPage(
        items=items,
        next_cursor=str(offset + limit) if result.more else None,
        chips=[ChipOut(field=c.field, value=c.value, negated=c.negated) for c in result.chips],
        warnings=result.warnings,
        semantic=result.semantic,
    )


class CountOut(BaseModel):
    messages: int
    conversations: int
    unread_conversations: int


@router.get("/search/count", response_model=CountOut)
async def search_count(
    account: Linked,
    db: DB,
    settings: AppSettings,
    q: Annotated[str, Query(max_length=1000)] = "",
) -> CountOut:
    """How much mail matches a query (for rule previews and 'select all')."""
    messages, conversations, unread = await engine.count_matches(
        db, account.id, q, language=settings.search.language
    )
    return CountOut(messages=messages, conversations=conversations, unread_conversations=unread)


@router.get("/search/status", response_model=SearchStatus)
async def search_status(account: Linked, db: DB, settings: AppSettings) -> SearchStatus:
    """How much mail is indexed, and which AI features are available."""
    embedder = _embedder(settings.ai)
    llm = _llm(settings.ai)
    progress = await index_progress(db, account.id, embedder.model if embedder else None)
    return SearchStatus(
        **progress,
        embedding_model=embedder.model if embedder else None,
        language_model=llm.model if llm else None,
        language_model_is_cloud=bool(llm and llm.is_cloud),
    )


def _require_llm(settings: AppSettings) -> LLM:
    llm = _llm(settings.ai)
    if llm is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="No language model is configured. See the AI providers guide.",
        )
    return llm


@router.post("/search/interpret", response_model=InterpretOut)
async def interpret(
    body: InterpretIn, account: Linked, db: DB, settings: AppSettings
) -> InterpretOut:
    """Turn a plain-language description into a search query (not run)."""
    llm = _require_llm(settings)
    rows = (
        await db.execute(
            select(Mailbox.jmap_id, Mailbox.name, Mailbox.role, Mailbox.parent_jmap_id).where(
                Mailbox.account_id == account.id
            )
        )
    ).all()
    mailboxes = build_mailboxes([(r[0], r[1], r[2], r[3]) for r in rows])
    try:
        query, explanation = await assist.interpret(llm, body.text, mailboxes)
    except AIError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=str(e)) from e
    return InterpretOut(query=query, explanation=explanation)


@router.post("/ask", response_model=AskOut)
async def ask(body: AskIn, account: Linked, db: DB, settings: AppSettings) -> AskOut:
    """Answer a question from your mail, citing the messages used."""
    llm = _require_llm(settings)
    try:
        answer = await assist.ask(
            db,
            account.id,
            body.question,
            llm,
            _embedder(settings.ai),
            settings.search.language,
            tuning=_tuning(settings),
        )
    except AIError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=str(e)) from e
    return AskOut(
        answer=answer.text,
        found=answer.found,
        sources=[AskSource(**s.__dict__) for s in answer.sources],
        considered=answer.considered,
        model=llm.model,
        sent_to_cloud=llm.is_cloud and answer.considered > 0,
    )
