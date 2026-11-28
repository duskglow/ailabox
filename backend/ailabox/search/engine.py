"""Run searches: structured filters, full-text and semantic ranking, combined.

With free-text words in the query, two ranked lists are built:

- full-text: messages matching the whole query, ranked by ``ts_rank_cd``;
- semantic (if an embedding model is configured): messages whose text chunks are
  nearest the words' meaning, matching only the query's structured filters, so
  "invoice from the plumber" can find "your bill from Ace Plumbing".

They're merged with reciprocal rank fusion and grouped into conversations. Without
free text, matching conversations are listed newest first.
"""

from __future__ import annotations

import logging
import math
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox.ai.providers import AIError, Embedder
from ailabox.db.models import Mailbox
from ailabox.search.query import Chip, Compiler, build_mailboxes, chips, parse

log = logging.getLogger(__name__)

CANDIDATES = 300
RRF_K = 60
MAX_RESULTS = 1000
HIGHLIGHT_START = "\x02"
HIGHLIGHT_END = "\x03"

Sort = Literal["relevance", "date"]


@dataclass(frozen=True)
class SemanticTuning:
    """Which meaning-based matches are close enough to show (cosine distance)."""

    max_distance: float = 0.50
    margin: float = 0.08


@dataclass
class Hit:
    thread_id: str
    message_id: uuid.UUID
    score: float


@dataclass
class SearchResult:
    hits: list[Hit]
    more: bool
    chips: list[Chip]
    warnings: list[str]
    terms: list[str]
    semantic: bool
    snippets: dict[uuid.UUID, str] = field(default_factory=dict)


def _rank_query(terms: list[str]) -> str:
    """Terms as websearch_to_tsquery input: any of the words, phrases kept together."""
    return " or ".join(f'"{t}"' if " " in t else t for t in terms)


async def _mailboxes(db: AsyncSession, account_id: uuid.UUID) -> list[Any]:
    rows = (
        await db.execute(
            select(Mailbox.jmap_id, Mailbox.name, Mailbox.role, Mailbox.parent_jmap_id).where(
                Mailbox.account_id == account_id
            )
        )
    ).all()
    return build_mailboxes([tuple(r) for r in rows])  # type: ignore[misc]


@dataclass
class Matches:
    message_ids: list[uuid.UUID]
    truncated: bool
    warnings: list[str]


async def matching_messages(
    db: AsyncSession,
    account_id: uuid.UUID,
    q: str,
    *,
    language: str,
    limit: int,
    within: list[uuid.UUID] | None = None,
    mailboxes: list[Any] | None = None,
) -> Matches:
    """Every message matching a query (no ranking), newest first, up to ``limit``.

    ``within`` restricts matching to those message ids (used by rules).
    """
    mailboxes = mailboxes if mailboxes is not None else await _mailboxes(db, account_id)
    compiled = Compiler(mailboxes, language).compile(parse(q))
    extra = " AND m.id = ANY(:within)" if within is not None else ""
    rows = (
        await db.execute(
            text(
                f"""
                SELECT m.id FROM message m
                WHERE m.account_id = :a AND ({compiled.where}){extra}
                ORDER BY m.received_at DESC
                LIMIT :lim
                """  # noqa: S608 - the condition comes from the query compiler
            ),
            {**compiled.params, "a": account_id, "within": within, "lim": limit + 1},
        )
    ).scalars()
    ids = list(rows)
    return Matches(ids[:limit], len(ids) > limit, compiled.warnings)


async def count_matches(
    db: AsyncSession, account_id: uuid.UUID, q: str, *, language: str
) -> tuple[int, int, int]:
    """(messages, conversations, unread conversations) matching a query."""
    mailboxes = await _mailboxes(db, account_id)
    compiled = Compiler(mailboxes, language).compile(parse(q))
    row = (
        await db.execute(
            text(
                f"""
                SELECT count(*) AS messages,
                       count(DISTINCT thread_jmap_id) AS conversations,
                       count(DISTINCT thread_jmap_id) FILTER (WHERE NOT is_seen) AS unread
                FROM message m
                WHERE m.account_id = :a AND ({compiled.where})
                """  # noqa: S608 - the condition comes from the query compiler
            ),
            {**compiled.params, "a": account_id},
        )
    ).one()
    return int(row.messages), int(row.conversations), int(row.unread)


async def search(
    db: AsyncSession,
    account_id: uuid.UUID,
    q: str,
    *,
    language: str,
    embedder: Embedder | None,
    sort: Sort = "relevance",
    offset: int = 0,
    limit: int = 30,
    tuning: SemanticTuning = SemanticTuning(),
) -> SearchResult:
    mailboxes = await _mailboxes(db, account_id)
    node = parse(q)
    compiled = Compiler(mailboxes, language).compile(node)
    params = {**compiled.params, "a": account_id}
    terms = compiled.terms
    chip_list = chips(node)

    if not terms or sort == "date":
        rows = (
            await db.execute(
                text(
                    f"""
                    SELECT thread_jmap_id, (array_agg(id ORDER BY received_at DESC))[1] AS mid,
                           max(received_at) AS last
                    FROM message m
                    WHERE m.account_id = :a AND ({compiled.where})
                    GROUP BY thread_jmap_id
                    ORDER BY last DESC
                    LIMIT :lim OFFSET :off
                    """  # noqa: S608 - the condition comes from the query compiler
                ),
                {**params, "lim": limit + 1, "off": offset},
            )
        ).all()
        hits = [Hit(r.thread_jmap_id, r.mid, 0.0) for r in rows[:limit]]
        result = SearchResult(
            hits, len(rows) > limit, chip_list, compiled.warnings, terms, semantic=False
        )
        if terms:
            result.snippets = await _snippets(db, hits, terms, language)
        return result

    scores: dict[uuid.UUID, float] = {}
    threads: dict[uuid.UUID, str] = {}
    received: dict[uuid.UUID, datetime] = {}

    full_text = (
        await db.execute(
            text(
                f"""
                SELECT m.id, m.thread_jmap_id, m.received_at,
                       ts_rank_cd(m.search_tsv,
                                  websearch_to_tsquery(CAST(:lang AS regconfig), :rank)) AS r
                FROM message m
                WHERE m.account_id = :a AND ({compiled.where})
                ORDER BY r DESC NULLS LAST, m.received_at DESC
                LIMIT {CANDIDATES}
                """  # noqa: S608 - the condition comes from the query compiler
            ),
            {**params, "rank": _rank_query(terms)},
        )
    ).all()
    for rank, row in enumerate(full_text):
        scores[row.id] = scores.get(row.id, 0.0) + 1.0 / (RRF_K + rank)
        threads[row.id] = row.thread_jmap_id
        received[row.id] = row.received_at

    semantic = False
    if embedder is not None:
        semantic_rows = await _semantic(
            db, account_id, node, mailboxes, language, embedder, terms, tuning
        )
        if semantic_rows is not None:
            semantic = True
            for rank, (mid, thread, when, _dist) in enumerate(semantic_rows):
                scores[mid] = scores.get(mid, 0.0) + 1.0 / (RRF_K + rank)
                threads[mid] = thread
                received[mid] = when

    # A small recency bonus breaks ties between equally good matches.
    now = datetime.now(UTC)
    for mid in scores:
        age_days = max(0.0, (now - received[mid]).total_seconds() / 86400)
        scores[mid] += 0.002 * math.exp(-age_days / 365)

    best: dict[str, Hit] = {}
    for mid, score in scores.items():
        thread = threads[mid]
        if thread not in best or score > best[thread].score:
            best[thread] = Hit(thread, mid, score)
    ranked = sorted(best.values(), key=lambda h: h.score, reverse=True)[:MAX_RESULTS]
    page = ranked[offset : offset + limit]
    result = SearchResult(
        page,
        offset + limit < len(ranked),
        chip_list,
        compiled.warnings,
        terms,
        semantic,
    )
    result.snippets = await _snippets(db, page, terms, language)
    return result


async def _semantic(
    db: AsyncSession,
    account_id: uuid.UUID,
    node: Any,
    mailboxes: list[Any],
    language: str,
    embedder: Embedder,
    terms: list[str],
    tuning: SemanticTuning = SemanticTuning(),
) -> list[tuple[uuid.UUID, str, datetime, float]] | None:
    """Messages nearest in meaning, or None if semantic search isn't available yet."""
    model = embedder.model
    dims = await db.scalar(
        text(
            "SELECT vector_dims(embedding) FROM message_chunk "
            "WHERE account_id = :a AND model = :model LIMIT 1"
        ),
        {"a": account_id, "model": model},
    )
    if not dims:
        return None
    try:
        [vector] = await embedder.embed([" ".join(terms)], "query")
    except AIError as e:
        log.warning("Semantic search unavailable: %s", e)
        return None
    structural = Compiler(mailboxes, language, ignore_text=True).compile(node)
    model_literal = model.replace("'", "''")
    d = int(dims)
    await db.execute(text("SET LOCAL hnsw.ef_search = 200"))
    rows = (
        await db.execute(
            text(
                f"""
                SELECT c.message_id, m.thread_jmap_id, m.received_at,
                       c.embedding::vector({d}) <=> CAST(:qv AS vector({d})) AS dist
                FROM message_chunk c
                JOIN message m ON m.id = c.message_id
                WHERE c.model = '{model_literal}' AND c.account_id = :a
                  AND ({structural.where})
                ORDER BY c.embedding::vector({d}) <=> CAST(:qv AS vector({d}))
                LIMIT {CANDIDATES}
                """  # noqa: S608 - model is escaped config; condition from the compiler
            ),
            {**structural.params, "a": account_id, "qv": str(vector)},
        )
    ).all()
    if not rows:
        return []
    # Keep matches close to the best one. Unrelated mail sits at a fairly constant
    # distance, so a fixed cut-off either drops good matches for vague queries or lets
    # noise through for precise ones; the gap from the best match separates them.
    cutoff = min(tuning.max_distance, float(rows[0].dist) + tuning.margin)
    seen: dict[uuid.UUID, tuple[uuid.UUID, str, datetime, float]] = {}
    for r in rows:
        if r.dist > cutoff:
            break  # rows are sorted by distance
        if r.message_id not in seen:
            seen[r.message_id] = (r.message_id, r.thread_jmap_id, r.received_at, float(r.dist))
    return list(seen.values())


async def _snippets(
    db: AsyncSession, hits: list[Hit], terms: list[str], language: str
) -> dict[uuid.UUID, str]:
    if not hits:
        return {}
    rows = await db.execute(
        text(
            """
            SELECT message_id,
                   ts_headline(CAST(:lang AS regconfig), text,
                               websearch_to_tsquery(CAST(:lang AS regconfig), :rank),
                               :opts) AS snippet
            FROM message_text
            WHERE message_id = ANY(:ids)
            """
        ),
        {
            "lang": language,
            "rank": _rank_query(terms),
            "ids": [h.message_id for h in hits],
            "opts": (
                f"StartSel={HIGHLIGHT_START},StopSel={HIGHLIGHT_END},MaxWords=28,MinWords=10,"
                "MaxFragments=2,FragmentDelimiter= … "
            ),
        },
    )
    return {r.message_id: " ".join(r.snippet.split()) for r in rows}
