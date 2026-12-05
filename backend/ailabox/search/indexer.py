"""Background search indexing: body text, full-text vectors and embeddings.

Sync only copies message metadata. The indexer then works through messages newest
first, in small batches:

1. fetches body text from Stalwart and builds the weighted full-text vector
   (subject, then people and attachment names, then body);
2. if an embedding model is configured, splits the text into chunks and stores their
   embeddings. Switching models re-embeds in the background; until it finishes,
   semantic search uses whatever is already embedded with the current model.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ailabox import brief, policy, senders
from ailabox.ai import backlog, records
from ailabox.ai.classify import classify_pending
from ailabox.ai.providers import AIError, Embedder, llm_from_settings
from ailabox.config import Settings
from ailabox.db.models import Message, MessageChunk, MessageText
from ailabox.jmap.client import JmapClient, JmapError
from ailabox.mail.compose import html_to_text
from ailabox.push.notify import notify_pending
from ailabox.risk import learned
from ailabox.risk.scorer import score_pending
from ailabox.rules.engine import run_pending
from ailabox.safe import clean
from ailabox.translate.detect import detect

log = logging.getLogger(__name__)

TEXT_BATCH = 40
EMBED_MESSAGES_BATCH = 24
LANG_BATCH = 200
MAX_BODY_BYTES = 256 * 1024
MAX_TEXT_CHARS = 100_000
CHUNK_CHARS = 1200
CHUNK_OVERLAP = 150
MAX_CHUNKS = 8
MAX_NAMES = 100  # attachment names indexed per message
MAX_NAME_CHARS = 255
MAX_EMBED_HEADER = 500  # subject and senders at the top of the first chunk

_QUOTE_HEADER = re.compile(r"^On .{5,200} wrote:\s*$", re.IGNORECASE)
_SIGNATURE = re.compile(r"^(-- ?|__+|Sent from my .*)$")


def own_text(body: str) -> str:
    """The part of a message its author wrote: quoted replies and signatures removed.

    Used for embeddings, so a reply doesn't look like the message it quotes.
    """
    lines: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith(">") or _QUOTE_HEADER.match(stripped):
            continue
        if _SIGNATURE.match(stripped):
            break
        lines.append(line.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def chunks(header: str, body: str) -> list[str]:
    """Split text into overlapping chunks; the first carries subject and sender."""
    body = body.strip()
    if not body:
        return [header]
    out: list[str] = []
    start = 0
    while start < len(body) and len(out) < MAX_CHUNKS:
        end = min(len(body), start + CHUNK_CHARS)
        if end < len(body):
            # Break at a paragraph or sentence boundary near the end if there is one.
            window = body[start:end]
            cut = max(window.rfind("\n\n"), window.rfind(". "))
            if cut > CHUNK_CHARS // 2:
                end = start + cut + 1
        piece = body[start:end].strip()
        out.append(f"{header}\n\n{piece}" if not out else piece)
        if end >= len(body):
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return out


def _index_name(model: str, dims: int) -> str:
    digest = hashlib.sha256(f"{model}:{dims}".encode()).hexdigest()[:12]
    return f"ix_message_chunk_hnsw_{digest}"


class Indexer:
    def __init__(
        self,
        jmap: JmapClient,
        sessionmaker: async_sessionmaker[AsyncSession],
        settings: Settings,
        embedder: Embedder | None,
    ):
        self.jmap = jmap
        self.sessionmaker = sessionmaker
        self.settings = settings
        self.embedder = embedder
        self.llm = llm_from_settings(settings.ai)
        self._vector_indexes: set[str] = set()

    # --- text ----------------------------------------------------------------------

    async def index_text(self, account_id: uuid.UUID, jmap_account: str) -> int:
        """Index one batch of messages without text. Returns how many were done."""
        async with self.sessionmaker() as db:
            rows = (
                await db.execute(
                    select(Message.id, Message.jmap_id)
                    .where(Message.account_id == account_id, Message.text_indexed_at.is_(None))
                    .order_by(Message.received_at.desc())
                    .limit(TEXT_BATCH)
                )
            ).all()
        if not rows:
            return 0
        by_jmap = {j: i for i, j in rows}
        try:
            result = await self.jmap.call(
                "Email/get",
                {
                    "accountId": jmap_account,
                    "ids": list(by_jmap),
                    "properties": ["id", "textBody", "htmlBody", "bodyValues", "attachments"],
                    "fetchTextBodyValues": True,
                    "fetchHTMLBodyValues": True,
                    "maxBodyValueBytes": MAX_BODY_BYTES,
                },
            )
        except JmapError:
            log.exception("Indexing: Email/get failed for account %s", account_id)
            return 0
        found: dict[str, dict[str, Any]] = {e["id"]: e for e in result.get("list", [])}
        lang = self.settings.search.language
        async with self.sessionmaker() as db:
            for jmap_id, message_id in by_jmap.items():
                # Each message in its own savepoint: one that can't be indexed is marked
                # done without text and logged, and never holds up the others.
                try:
                    email = found.get(jmap_id)
                    body = clean(self._body(email), MAX_TEXT_CHARS) if email else ""
                    names = [
                        clean(a.get("name"), MAX_NAME_CHARS)
                        for a in (email or {}).get("attachments") or []
                        if isinstance(a, dict) and a.get("name")
                    ][:MAX_NAMES]
                    async with db.begin_nested():
                        await self._store_text(db, message_id, body, names, lang)
                except Exception:
                    log.exception("Indexing: message %s can't be indexed; skipping it", message_id)
                    async with db.begin_nested():
                        await db.execute(
                            update(Message)
                            .where(Message.id == message_id)
                            .values(text_indexed_at=func.now())
                        )
            await db.commit()
        return len(rows)

    @staticmethod
    async def _store_text(
        db: AsyncSession, message_id: uuid.UUID, body: str, names: list[str], lang: str
    ) -> None:
        await db.execute(
            text(
                """
                        UPDATE message SET
                          attachment_names = :names,
                          text_indexed_at = now(),
                          search_tsv =
                            setweight(to_tsvector(CAST(:lang AS regconfig), subject), 'A') ||
                            setweight(to_tsvector('simple',
                              coalesce((SELECT string_agg(
                                  coalesce(a->>'name', '') || ' ' || coalesce(a->>'email', ''), ' ')
                                FROM jsonb_array_elements("from" || "to" || cc) a), '')
                              || ' ' || array_to_string(CAST(:names AS text[]), ' ')), 'B') ||
                            setweight(to_tsvector(CAST(:lang AS regconfig), :body), 'C')
                        WHERE id = :id
                        """
            ),
            {"id": message_id, "names": names, "lang": lang, "body": body},
        )
        stmt = insert(MessageText).values(message_id=message_id, text=body)
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=["message_id"], set_={"text": stmt.excluded.text}
            )
        )

    @staticmethod
    def _body(email: dict[str, Any]) -> str:
        """The text people actually see.

        When a message has HTML, that's what mail apps show, and the plain-text
        alternative is often a stub ("view this email in your browser"), so the HTML is
        converted and used. Otherwise the plain-text parts are used.
        """
        values = email.get("bodyValues") or {}

        def collect(parts: list[dict[str, Any]], want_html: bool) -> list[str]:
            out: list[str] = []
            for p in parts:
                value = values.get(p.get("partId", ""), {}).get("value")
                if not value:
                    continue
                is_html = (p.get("type") or "").lower() == "text/html"
                if want_html and not is_html:
                    continue
                out.append(html_to_text(value) if is_html else value)
            return out

        html = collect(email.get("htmlBody") or [], want_html=True)
        chosen = html or collect(email.get("textBody") or [], want_html=False)
        return "\n\n".join(chosen)[:MAX_TEXT_CHARS]

    # --- languages -----------------------------------------------------------------

    async def detect_languages(self, account_id: uuid.UUID) -> int:
        """Tell the language of a batch of indexed messages. Returns how many were done."""
        async with self.sessionmaker() as db:
            rows = (
                await db.execute(
                    select(Message.id, MessageText.text)
                    .outerjoin(MessageText, MessageText.message_id == Message.id)
                    .where(
                        Message.account_id == account_id,
                        Message.lang_pending.is_(True),
                        Message.text_indexed_at.is_not(None),
                    )
                    .order_by(Message.received_at.desc())
                    .limit(LANG_BATCH)
                )
            ).all()
            if not rows:
                return 0

            def work() -> list[tuple[uuid.UUID, str | None]]:
                # What its author wrote, not the quoted message it may be replying to.
                return [(mid, detect(own_text(body or ""))) for mid, body in rows]

            found = await asyncio.to_thread(work)
            by_lang: dict[str | None, list[uuid.UUID]] = {}
            for mid, lang in found:
                by_lang.setdefault(lang, []).append(mid)
            for lang, ids in by_lang.items():
                await db.execute(
                    update(Message).where(Message.id.in_(ids)).values(lang=lang, lang_pending=False)
                )
            await db.commit()
            return len(rows)

    # --- embeddings ----------------------------------------------------------------

    async def embed(self, account_id: uuid.UUID) -> int:
        """Embed one batch of text-indexed messages. Returns how many were done."""
        if self.embedder is None:
            return 0
        model = self.embedder.model
        async with self.sessionmaker() as db:
            rows = (
                await db.execute(
                    select(Message.id, Message.subject, Message.from_, MessageText.text)
                    .join(MessageText, MessageText.message_id == Message.id)
                    .where(
                        Message.account_id == account_id,
                        Message.text_indexed_at.is_not(None),
                        Message.embedded_model.is_distinct_from(model),
                    )
                    .order_by(Message.received_at.desc())
                    .limit(EMBED_MESSAGES_BATCH)
                )
            ).all()
        if not rows:
            return 0
        pieces: list[tuple[uuid.UUID, int, str]] = []
        for message_id, subject, sender, body in rows:
            who = ", ".join(a.get("name") or a.get("email", "") for a in (sender or [])[:5])
            header = f"Subject: {subject}\nFrom: {who}"[:MAX_EMBED_HEADER]
            for n, piece in enumerate(chunks(header, own_text(body))):
                pieces.append((message_id, n, piece))
        ids = [r[0] for r in rows]
        try:
            vectors = await self._embed_pieces(pieces)
        except AIError as e:
            # Maybe the provider is down, maybe one message upsets it. Try them one by
            # one: if none works, wait and retry; otherwise the ones that fail are
            # marked done without embeddings, so they don't hold up the rest.
            log.warning("Embedding a batch failed (%s); trying messages one by one", e)
            kept: list[tuple[uuid.UUID, int, str]] = []
            vectors = []
            for mid in ids:
                own = [p for p in pieces if p[0] == mid]
                try:
                    got = await self._embed_pieces(own)
                except AIError as one:
                    log.warning("Embedding: message %s can't be embedded (%s)", mid, one)
                    continue
                kept.extend(own)
                vectors.extend(got)
            if not kept:
                return 0
            pieces = kept
        if not vectors:
            async with self.sessionmaker() as db:
                await db.execute(
                    update(Message).where(Message.id.in_(ids)).values(embedded_model=model)
                )
                await db.commit()
            return len(rows)
        dims = len(vectors[0])
        await self._ensure_vector_index(model, dims)
        async with self.sessionmaker() as db:
            await db.execute(delete(MessageChunk).where(MessageChunk.message_id.in_(ids)))
            await db.execute(
                insert(MessageChunk),
                [
                    {
                        "account_id": account_id,
                        "message_id": mid,
                        "chunk": n,
                        "text": piece,
                        "model": model,
                        "embedding": vec,
                    }
                    for (mid, n, piece), vec in zip(pieces, vectors, strict=True)
                ],
            )
            await db.execute(
                update(Message).where(Message.id.in_(ids)).values(embedded_model=model)
            )
            await db.commit()
        return len(rows)

    async def _embed_pieces(self, pieces: list[tuple[uuid.UUID, int, str]]) -> list[list[float]]:
        assert self.embedder is not None
        vectors: list[list[float]] = []
        size = max(1, self.settings.search.embed_batch_size)
        for i in range(0, len(pieces), size):
            vectors.extend(
                await self.embedder.embed([p[2] for p in pieces[i : i + size]], "document")
            )
        return vectors

    async def _ensure_vector_index(self, model: str, dims: int) -> None:
        name = _index_name(model, dims)
        if name in self._vector_indexes:
            return
        literal = model.replace("'", "''")
        async with self.sessionmaker() as db:
            await db.execute(
                text(
                    f"CREATE INDEX IF NOT EXISTS {name} ON message_chunk USING hnsw "
                    f"((embedding::vector({int(dims)})) vector_cosine_ops) "
                    f"WHERE model = '{literal}'"
                )
            )
            await db.commit()
        self._vector_indexes.add(name)

    # --- loop ----------------------------------------------------------------------

    async def run_account(
        self, account_id: uuid.UUID, jmap_account: str, wake: asyncio.Event
    ) -> None:
        """Keep one account indexed, in two loops side by side.

        Text, rules and notifications are quick; embeddings and AI wait on the model. Run
        together, a large import would get its full-text index only as fast as the model
        embeds. Apart, text keeps up with new mail, and the model works through what's
        embedded next.
        """
        ai_wake = asyncio.Event()

        async def text_steps() -> int:
            done = await self.index_text(account_id, jmap_account)
            # Rules run once new mail's text is indexed, so body words count.
            done += await run_pending(
                self.jmap, self.sessionmaker, account_id, jmap_account,
                self.settings.search.language,
            )  # fmt: skip
            # Devices hear about new mail once rules are done with it.
            try:
                await notify_pending(self.sessionmaker, self.settings, account_id)
            except Exception:
                log.exception("Account %s: notifications failed", account_id)
            # Scam checks: new mail first, then the rest of the mailbox. No model needed.
            done += await self.detect_languages(account_id)
            done += await score_pending(
                self.jmap, self.sessionmaker, self.settings, account_id, jmap_account
            )
            if done:
                ai_wake.set()  # there's new text to embed
            return done

        async def ai_steps() -> int:
            done = await self.embed(account_id)
            # Suggestions compare embeddings, so they come after embedding.
            done += await classify_pending(
                self.jmap, self.sessionmaker, self.settings, self.embedder, self.llm,
                account_id, jmap_account,
            )  # fmt: skip
            # Day View records for mail the classifier doesn't see (filed elsewhere, the
            # last 30 days when records began), newest first.
            done += await records.run_step(
                self.sessionmaker, self.settings, self.llm, account_id,
                self.embedder.model if self.embedder else None,
            )  # fmt: skip
            # Then a batch of any pass over existing mail; new mail always comes first.
            done += await backlog.run_step(self.sessionmaker, self.embedder, self.llm, account_id)
            # And categories for senders you asked about, if mail may go to the model.
            async with self.sessionmaker() as db:
                may_read = await policy.value(db, account_id, "ai.read_mail", self.settings)
            done += await senders.categorize_pending(
                self.sessionmaker, self.llm if may_read else None, account_id
            )
            # The junk detector learns from your mail once a day.
            await learned.maybe_train(
                self.sessionmaker, account_id, self.embedder.model if self.embedder else None
            )
            # Today's briefing is rewritten when new notes have come in.
            done += await brief.refresh(
                self.sessionmaker,
                self.settings,
                self.llm,
                account_id,
                self.embedder.model if self.embedder else None,
            )
            return done

        await asyncio.gather(
            self._loop("Indexing", account_id, text_steps, wake),
            self._loop("AI", account_id, ai_steps, ai_wake),
        )

    async def _loop(
        self,
        what: str,
        account_id: uuid.UUID,
        step: Callable[[], Awaitable[int]],
        wake: asyncio.Event,
    ) -> None:
        """Run ``step`` while it finds work, then wait to be woken (or a minute)."""
        pause = self.settings.search.index_pause_seconds
        while True:
            try:
                done = await step()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s failed for account %s", what, account_id)
                done = 0
                await asyncio.sleep(30)
            if done:
                await asyncio.sleep(pause)
                continue
            wake.clear()
            try:
                await asyncio.wait_for(wake.wait(), timeout=60)
            except TimeoutError:
                pass


async def index_progress(
    db: AsyncSession, account_id: uuid.UUID, model: str | None
) -> dict[str, int]:
    row = (
        await db.execute(
            text(
                """
                SELECT count(*) AS total,
                       count(*) FILTER (WHERE text_indexed_at IS NOT NULL) AS text_indexed,
                       count(*) FILTER (WHERE embedded_model = :model) AS embedded
                FROM message WHERE account_id = :a
                """
            ),
            {"a": account_id, "model": model or ""},
        )
    ).one()
    return {"total": row.total, "text_indexed": row.text_indexed, "embedded": row.embedded}
