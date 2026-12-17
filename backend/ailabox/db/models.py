"""Database models.

Every user-owned table carries ``account_id``. The first UI is single-user, but the
schema is multi-account from the start so adding users later needs no data rewrite.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Index,
    MetaData,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Account(TimestampMixin, Base):
    """A mailbox owner. Maps to one Stalwart account."""

    __tablename__ = "account"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    stalwart_principal: Mapped[str | None] = mapped_column(String(200), unique=True)
    # JMAP account id of the linked Stalwart account; None until a mailbox is linked.
    jmap_account_id: Mapped[str | None] = mapped_column(String(100))
    email_address: Mapped[str | None] = mapped_column(String(320))
    # Small per-account preferences (see api/v1/later.py), e.g. {"undo_seconds": 10}.
    preferences: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )

    users: Mapped[list[User]] = relationship(back_populates="account")


class User(TimestampMixin, Base):
    """A person who can log in to the web app."""

    __tablename__ = "user"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False, index=True
    )
    username: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    totp_secret: Mapped[str | None] = mapped_column(String(64))
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    totp_last_counter: Mapped[int | None] = mapped_column()
    # Set by an administrator: can't sign in, and sessions and tokens stop working.
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A temporary password from an administrator: choose your own before anything else.
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default=text("false")
    )

    account: Mapped[Account] = relationship(back_populates="users")


class Session(Base):
    """A browser login session. Only a hash of the token is stored."""

    __tablename__ = "session"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of token
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    csrf_token: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    user_agent: Mapped[str | None] = mapped_column(String(400))
    ip_address: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (Index("ix_session_expires_at", "expires_at"),)


class ApiToken(TimestampMixin, Base):
    """A personal access token for scripts and other clients."""

    __tablename__ = "api_token"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(50)), nullable=False, default=list)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Mailbox(Base):
    """A JMAP mailbox, shown in Ailabox as a label (or a system view for roles)."""

    __tablename__ = "mailbox"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    jmap_id: Mapped[str] = mapped_column(String(100), nullable=False)
    parent_jmap_id: Mapped[str | None] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str | None] = mapped_column(String(50))
    sort_order: Mapped[int] = mapped_column(default=0, nullable=False)
    total_emails: Mapped[int] = mapped_column(default=0, nullable=False)
    unread_emails: Mapped[int] = mapped_column(default=0, nullable=False)
    total_threads: Mapped[int] = mapped_column(default=0, nullable=False)
    unread_threads: Mapped[int] = mapped_column(default=0, nullable=False)

    __table_args__ = (Index("uq_mailbox_account_id_jmap_id", "account_id", "jmap_id", unique=True),)


SENDER_EMAIL_SQL = "lower(btrim(coalesce(\"from\"->0->>'email', '')))"
SENDER_DOMAIN_SQL = f"split_part({SENDER_EMAIL_SQL}, '@', 2)"
# The sender's display name, normalised for comparing (ailabox/risk/history.py).
SENDER_NAME_SQL = (
    "lower(regexp_replace(btrim(coalesce(\"from\"->0->>'name', '')), " r"'\s+', ' ', 'g'))"
)


class Message(Base):
    """Index row for one email. The message itself stays in Stalwart."""

    __tablename__ = "message"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    jmap_id: Mapped[str] = mapped_column(String(100), nullable=False)
    thread_jmap_id: Mapped[str] = mapped_column(String(100), nullable=False)
    blob_id: Mapped[str] = mapped_column(String(200), nullable=False)
    mailbox_ids: Mapped[list[str]] = mapped_column(ARRAY(String(100)), nullable=False)
    keywords: Mapped[list[str]] = mapped_column(ARRAY(String(100)), nullable=False)
    is_seen: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_flagged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_draft: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_answered: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    message_id_header: Mapped[str | None] = mapped_column(Text)
    in_reply_to: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    references: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    subject: Mapped[str] = mapped_column(Text, nullable=False, default="")
    from_: Mapped[list[dict[str, str]]] = mapped_column("from", JSONB, nullable=False)
    to: Mapped[list[dict[str, str]]] = mapped_column(JSONB, nullable=False)
    cc: Mapped[list[dict[str, str]]] = mapped_column(JSONB, nullable=False)
    bcc: Mapped[list[dict[str, str]]] = mapped_column(JSONB, nullable=False)
    reply_to: Mapped[list[dict[str, str]]] = mapped_column(JSONB, nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    size: Mapped[int] = mapped_column(nullable=False, default=0)
    preview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    has_attachment: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    list_id: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
    # Search index, filled in the background by the indexer (see ailabox/search/indexer.py).
    search_tsv: Mapped[Any | None] = mapped_column(TSVECTOR)
    attachment_names: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default="{}"
    )
    text_indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    embedded_model: Mapped[str | None] = mapped_column(String(200))
    # Set for newly arrived inbox mail; cleared once rules have run on it.
    rules_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # Set alongside rules_pending; cleared once suggestions and AI tags are done.
    ai_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # Set alongside rules_pending; cleared once devices have been notified (after rules,
    # so mail a rule moves out of the inbox doesn't notify).
    push_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # Tags from the language model, e.g. "needs-reply". Searchable as tag:NAME.
    ai_tags: Mapped[list[str]] = mapped_column(
        ARRAY(String(50)), nullable=False, default=list, server_default="{}"
    )
    ai_note: Mapped[str | None] = mapped_column(Text)
    # One or two lines from the language model on what the message is about, for the
    # Today briefing. Never written for mail that scores as a likely scam.
    ai_digest: Mapped[str | None] = mapped_column(Text)
    # What kind of mail the language model took it for (ai/classify.py KINDS), e.g.
    # "marketing". Today leaves newsletters, marketing and surveys out of its summary.
    ai_kind: Mapped[str | None] = mapped_column(String(20))
    # The language it's written in (ISO 639-1), if it could be told (ailabox/translate).
    lang: Mapped[str | None] = mapped_column(String(8))
    # Set until its language has been looked at.
    lang_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    # Set until the scam checks have looked at it (ailabox/risk/scorer.py).
    risk_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    # Set until it has a MessageRecord (Day View, ailabox/ai/records.py).
    record_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # Who sent it, for grouping by sender. Postgres keeps these in step with "from".
    sender_email: Mapped[str] = mapped_column(
        Text, Computed(SENDER_EMAIL_SQL, persisted=True), nullable=False
    )
    sender_domain: Mapped[str] = mapped_column(
        Text, Computed(SENDER_DOMAIN_SQL, persisted=True), nullable=False
    )

    __table_args__ = (
        Index("uq_message_account_id_jmap_id", "account_id", "jmap_id", unique=True),
        Index("ix_message_account_received", "account_id", "received_at", "id"),
        Index("ix_message_account_thread", "account_id", "thread_jmap_id"),
        Index("ix_message_mailbox_ids", "mailbox_ids", postgresql_using="gin"),
        # Finds a message by Message-ID (the importer uses it to avoid duplicates).
        Index("ix_message_account_message_id", "account_id", text("lower(message_id_header)")),
        Index("ix_message_account_sender_domain", "account_id", "sender_domain"),
        Index("ix_message_account_sender_email", "account_id", "sender_email"),
        Index(
            "ix_message_lang_pending",
            "account_id",
            "received_at",
            postgresql_where=text("lang_pending AND text_indexed_at IS NOT NULL"),
        ),
        Index(
            "ix_message_record_pending",
            "account_id",
            "received_at",
            postgresql_where=text("record_pending"),
        ),
        Index(
            "ix_message_risk_pending",
            "account_id",
            "received_at",
            postgresql_where=text("risk_pending"),
        ),
        Index(
            "ix_message_account_sender_name",
            "account_id",
            text(SENDER_NAME_SQL),
        ),
    )


class MessageRisk(Base):
    """How likely a message is to be a scam, and why (ailabox/risk)."""

    __tablename__ = "message_risk"

    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("message.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    score: Mapped[int] = mapped_column(nullable=False, default=0)
    level: Mapped[str] = mapped_column(String(12), nullable=False, default="ok")
    # [{code, weight, detail, hard}], strongest first. Includes the model's view if any.
    reasons: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    checks_version: Mapped[int] = mapped_column(nullable=False, default=0)
    model_score: Mapped[float | None] = mapped_column()
    # Text read from the message's pictures (ailabox/risk/ocr.py), if any: checked like
    # the body, and shown to the language model.
    image_text: Mapped[str | None] = mapped_column(Text)
    # Whether the sender's domain passed DMARC (None: not known, e.g. scored before this
    # was kept). Day View trusts monitors and accounts only when it did.
    authenticated: Mapped[bool | None] = mapped_column(Boolean)
    # From your own systems (ailabox/risk/sources.py): "network" or "domain". Such mail
    # also counts as authenticated, and as a known sender for Day View's monitors.
    trusted_source: Mapped[str | None] = mapped_column(String(12))
    # What you said (ailabox/risk/verdict.py): "scam" or "ok". It decides ``level``
    # whatever the checks find, now or when the mail is scored again; ``score`` and
    # ``reasons`` stay what the checks found, so the two can be compared.
    verdict: Mapped[str | None] = mapped_column(String(8))
    verdict_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scored_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    __table_args__ = (
        Index(
            "ix_message_risk_flagged",
            "account_id",
            "level",
            postgresql_where=text("level <> 'ok'"),
        ),
    )


class MessageTranslation(Base):
    """A message's text translated into one language, kept so it's translated once."""

    __tablename__ = "message_translation"

    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("message.id", ondelete="CASCADE"), primary_key=True
    )
    target: Mapped[str] = mapped_column(String(8), primary_key=True)
    source: Mapped[str] = mapped_column(String(8), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    engine: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class Brief(Base):
    """One day's Today briefing for an account: the written summary and when it was read."""

    __tablename__ = "brief"

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    tz: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    # {"paragraphs": [{"sentences": [{"text", "refs": [message ids]}]}], "omitted": n}
    content: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # What the summary was written from, to tell when it's out of date.
    source_hash: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(200))
    generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    # When Today was last opened, to mark what's new since.
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    previous_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MessageText(Base):
    """Plain text of a message body, for search snippets and Ask mode."""

    __tablename__ = "message_text"

    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("message.id", ondelete="CASCADE"), primary_key=True
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)


class MessageChunk(Base):
    """A slice of a message's text with its embedding, for semantic search.

    ``embedding`` has no fixed dimension so the model can change; the vector index is
    created per model by the indexer (an expression index on the cast column).
    """

    __tablename__ = "message_chunk"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("message.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chunk: Mapped[int] = mapped_column(nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    embedding: Mapped[Any] = mapped_column(Vector(), nullable=False)

    __table_args__ = (Index("ix_message_chunk_account_model", "account_id", "model"),)


class SavedView(TimestampMixin, Base):
    """A named search shown in the sidebar."""

    __tablename__ = "saved_view"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    sort: Mapped[str] = mapped_column(String(20), nullable=False, default="date")
    icon: Mapped[str | None] = mapped_column(String(16))
    position: Mapped[int] = mapped_column(nullable=False, default=0)


class Rule(TimestampMixin, Base):
    """When new mail matches ``query``, apply ``actions``."""

    __tablename__ = "rule"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    # [{"type": "add_label", "mailbox_id": "..."}, {"type": "archive"}, ...]
    actions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    stop: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    position: Mapped[int] = mapped_column(nullable=False, default=0)
    match_count: Mapped[int] = mapped_column(nullable=False, default=0)
    last_matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RuleLog(Base):
    """What a rule did to which message, for 'why did this happen?'."""

    __tablename__ = "rule_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    rule_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("rule.id", ondelete="SET NULL"), index=True
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("message.id", ondelete="CASCADE"), nullable=False, index=True
    )
    actions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class Suggestion(Base):
    """A proposed label for a message, and what the user did with it."""

    __tablename__ = "suggestion"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("message.id", ondelete="CASCADE"), nullable=False, index=True
    )
    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("mailbox.id", ondelete="CASCADE"), nullable=False, index=True
    )
    confidence: Mapped[float] = mapped_column(nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # similar | llm
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # pending | accepted | rejected | auto
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_suggestion_account_status", "account_id", "status"),
        Index("uq_suggestion_message_mailbox", "message_id", "mailbox_id", unique=True),
    )


class LabelSetting(Base):
    """Per-label AI preferences."""

    __tablename__ = "label_setting"

    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("mailbox.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    suggest: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Apply suggestions automatically at or above this confidence; None: never.
    auto_apply_at: Mapped[float | None] = mapped_column()


class Snooze(Base):
    """A conversation moved to Snoozed until ``wake_at``, when it returns to the inbox."""

    __tablename__ = "snooze"

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), primary_key=True
    )
    thread_jmap_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    wake_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class SenderDecision(Base):
    """What to do with mail from one sender: a domain (``example.com``) or an address.

    Applied to mail that's already here when decided, and to new mail as it arrives,
    after rules (ailabox/senders.py). Also holds the language model's category for the
    sender, if one was asked for.
    """

    __tablename__ = "sender_decision"

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(320), primary_key=True)
    # keep | low | spam; None: not decided (a row may exist just for its category)
    decision: Mapped[str | None] = mapped_column(String(10))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    category: Mapped[str | None] = mapped_column(String(20))
    category_reason: Mapped[str | None] = mapped_column(Text)
    category_pending: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    categorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index(
            "ix_sender_decision_pending",
            "account_id",
            postgresql_where=text("category_pending"),
        ),
    )


class SortRun(Base):
    """A pass over mail you already have, suggesting labels for it (ailabox/ai/backlog.py)."""

    __tablename__ = "sort_run"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False, index=True
    )
    scope: Mapped[str] = mapped_column(String(20), nullable=False)  # inbox | unlabelled
    since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    use_llm: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # running | done | cancelled
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="running")
    total: Mapped[int] = mapped_column(nullable=False, default=0)
    processed: Mapped[int] = mapped_column(nullable=False, default=0)
    suggested: Mapped[int] = mapped_column(nullable=False, default=0)
    # Where the pass has got to: it walks mail newest first, by (received_at, id).
    cursor_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cursor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # Set while the pass waits for the indexer to embed the mail it reaches next.
    waiting: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ImportJob(TimestampMixin, Base):
    """An import from another provider (IMAP) or from files, re-runnable for new mail."""

    __tablename__ = "import_job"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # imap | mbox | maildir
    # IMAP: host, port, security, verify_tls, username. Files: path.
    source: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # The IMAP password, encrypted with the instance key (ailabox.keys.encrypt).
    secret: Mapped[str | None] = mapped_column(Text)
    # queued | running | done | failed | cancelled
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    # Recent per-message problems: [{"folder", "uid", "error"}], newest last, capped.
    problems: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ImportFolder(Base):
    """Progress through one source folder of an import."""

    __tablename__ = "import_folder"

    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("import_job.id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)  # role | label | all | skip
    target: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(nullable=False, default=0)
    validity: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    last_uid: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    source_count: Mapped[int | None] = mapped_column()
    imported: Mapped[int] = mapped_column(nullable=False, default=0)  # stored as new messages
    linked: Mapped[int] = mapped_column(nullable=False, default=0)  # already there; label added
    skipped: Mapped[int] = mapped_column(nullable=False, default=0)  # duplicates, deleted
    failed: Mapped[int] = mapped_column(nullable=False, default=0)
    # Source UIDs that failed, tried again first when the import runs again.
    retry_uids: Mapped[list[int]] = mapped_column(
        ARRAY(BigInteger), nullable=False, default=list, server_default="{}"
    )


class ImportSeen(Base):
    """Messages already imported into an account, so no message is stored twice."""

    __tablename__ = "import_seen"

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(300), primary_key=True)  # see sources.message_key
    email_jmap_id: Mapped[str] = mapped_column(String(100), nullable=False)


class Contact(Base):
    """Index row for one contact card. The card itself stays in Stalwart.

    Stalwart's contact search matches whole words and can't sort, so suggestions and
    the contact list read this index instead. A full sync rebuilds it.
    """

    __tablename__ = "contact"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    jmap_id: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)  # shown name, never empty
    sort_key: Mapped[str] = mapped_column(Text, nullable=False)
    emails: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    organization: Mapped[str] = mapped_column(Text, nullable=False)
    card: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)  # JSContact, RFC 9553

    __table_args__ = (
        Index("uq_contact_account_id_jmap_id", "account_id", "jmap_id", unique=True),
        Index("ix_contact_account_id_sort_key", "account_id", "sort_key"),
    )


class PgpKey(TimestampMixin, Base):
    """An OpenPGP key: one of mine (with its secret part) or someone else's public key.

    My secret keys are stored encrypted with the instance secret (ailabox.keys), as are
    passphrases of imported keys. Ailabox holds them so it can read and send encrypted
    mail for you; see docs/encryption.md.
    """

    __tablename__ = "pgp_key"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    fingerprint: Mapped[str] = mapped_column(String(80), nullable=False)
    own: Mapped[bool] = mapped_column(Boolean, nullable=False)
    emails: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)  # lower-case
    user_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    public: Mapped[str] = mapped_column(Text, nullable=False)  # armored certificate
    secret: Mapped[str | None] = mapped_column(Text)  # keys.encrypt(armored secret key)
    passphrase: Mapped[str | None] = mapped_column(Text)  # keys.encrypt(passphrase)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Autocrypt: when the key was last seen in a message, and whether its owner asked
    # for encryption (prefer-encrypt=mutual).
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    prefer_encrypt: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    __table_args__ = (
        Index("uq_pgp_key_account_id_fingerprint", "account_id", "fingerprint", unique=True),
    )


class SmimeCert(TimestampMixin, Base):
    """An S/MIME certificate: mine (with its private key) or someone else's.

    My private keys are stored encrypted with the instance secret (ailabox.keys).
    ``trusted`` marks certificates I chose to trust without a certificate authority:
    my own and ones I imported. Ones collected from signed mail aren't.
    """

    __tablename__ = "smime_cert"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)  # SHA-256
    own: Mapped[bool] = mapped_column(Boolean, nullable=False)
    trusted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    emails: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)  # lower-case
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    issuer: Mapped[str] = mapped_column(Text, nullable=False)
    not_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    can_encrypt: Mapped[bool] = mapped_column(Boolean, nullable=False)
    cert: Mapped[str] = mapped_column(Text, nullable=False)  # PEM
    chain: Mapped[str | None] = mapped_column(Text)  # PEM, issuers of my certificate
    key: Mapped[str | None] = mapped_column(Text)  # keys.encrypt(PEM private key)
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # imported or message

    __table_args__ = (
        Index("uq_smime_cert_account_id_fingerprint", "account_id", "fingerprint", unique=True),
    )


class ScheduledSend(Base):
    """A message held by the mail server until ``send_at`` (send later).

    It waits in the Scheduled folder; once the server has sent it, the worker moves it to
    Sent and deletes this row.
    """

    __tablename__ = "scheduled_send"

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), primary_key=True
    )
    submission_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    email_jmap_id: Mapped[str] = mapped_column(String(100), nullable=False)
    thread_jmap_id: Mapped[str] = mapped_column(String(100), nullable=False)
    send_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class SyncState(Base):
    """Last JMAP state synced, per account and data type."""

    __tablename__ = "sync_state"

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), primary_key=True
    )
    data_type: Mapped[str] = mapped_column(String(50), primary_key=True)
    state: Mapped[str] = mapped_column(String(200), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class PushSubscription(Base):
    """A browser or installed app that gets notifications for new mail (Web Push)."""

    __tablename__ = "push_subscription"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    endpoint: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    p256dh: Mapped[str] = mapped_column(String(200), nullable=False)
    auth: Mapped[str] = mapped_column(String(100), nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False)  # e.g. "Firefox on Android"
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failures: Mapped[int] = mapped_column(default=0, nullable=False)

    __table_args__ = (Index("ix_push_subscription_account_id", "account_id"),)


class MessageRecord(Base):
    """What a received message is, for Day View (ailabox/ai/records.py).

    Every received message gets one, so a day's messages can always be counted from
    records: status says whether it was classified, or why not.
    """

    __tablename__ = "message_record"

    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("message.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), nullable=False
    )
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # classified | unclassified | spam | scam | self | unread (no model read it)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # conversation | monitor | account | promotional (classified only)
    kind: Mapped[str | None] = mapped_column(String(16))
    proposed_kind: Mapped[str | None] = mapped_column(String(16))
    trust: Mapped[str | None] = mapped_column(String(12))  # trusted | unknown | suspicious
    needs_you: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    urgency: Mapped[str | None] = mapped_column(String(10))  # low | normal | high | critical
    deadline: Mapped[date | None] = mapped_column(Date)
    entity_key: Mapped[str | None] = mapped_column(String(200))
    entity_label: Mapped[str | None] = mapped_column(String(200))
    entity_type: Mapped[str | None] = mapped_column(String(40))
    payload: Mapped[str | None] = mapped_column(String(200))
    event_state: Mapped[str | None] = mapped_column(String(10))  # firing | resolved | info
    resolves: Mapped[str | None] = mapped_column(String(200))
    reading: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    asks: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    turn: Mapped[str | None] = mapped_column(String(8))  # you | them | unclear
    confidence: Mapped[float | None] = mapped_column()
    judge: Mapped[str | None] = mapped_column(String(20))
    model: Mapped[str | None] = mapped_column(String(120))  # the language model that judged
    catalogue_version: Mapped[int | None] = mapped_column()
    notes: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    __table_args__ = (
        Index("ix_message_record_account_received", "account_id", "received_at"),
        Index("ix_message_record_account_entity", "account_id", "entity_key"),
    )


class Policy(Base):
    """What an administrator decided for a managed setting (ailabox/policy.py).

    ``scope`` is "all" (everyone, ``scope_id`` NULL) for now; per-account overrides and
    groups add scopes with a ``scope_id``.
    """

    __tablename__ = "policy"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    key: Mapped[str] = mapped_column(String(100), nullable=False)
    scope: Mapped[str] = mapped_column(String(10), nullable=False, default="all")
    scope_id: Mapped[uuid.UUID | None] = mapped_column()
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))

    __table_args__ = (
        Index(
            "uq_policy_key_scope_everyone", "key", "scope", unique=True,
            postgresql_where=text("scope_id IS NULL"),
        ),
        Index(
            "uq_policy_key_scope_id", "key", "scope", "scope_id", unique=True,
            postgresql_where=text("scope_id IS NOT NULL"),
        ),
    )  # fmt: skip


class InstanceSetting(Base):
    """Instance-wide key/value state (e.g. setup completion)."""

    __tablename__ = "instance_setting"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
