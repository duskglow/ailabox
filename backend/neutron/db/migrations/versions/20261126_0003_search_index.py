"""Search index: full-text vector, body text, attachment names, embedding chunks.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _require_extensions() -> None:
    bind = op.get_bind()
    installed = set(bind.execute(sa.text("SELECT extname FROM pg_extension")).scalars())
    for ext in ("vector", "pg_trgm"):
        if ext in installed:
            continue
        try:
            with bind.begin_nested():
                bind.execute(sa.text(f'CREATE EXTENSION IF NOT EXISTS "{ext}"'))
        except Exception as e:
            raise RuntimeError(
                f"Neutron's database needs the '{ext}' extension. Ask a PostgreSQL superuser "
                f"to run, in this database: CREATE EXTENSION {ext};"
            ) from e


def upgrade() -> None:
    _require_extensions()
    op.add_column("message", sa.Column("search_tsv", postgresql.TSVECTOR(), nullable=True))
    op.add_column(
        "message",
        sa.Column(
            "attachment_names",
            postgresql.ARRAY(sa.Text()),
            server_default="{}",
            nullable=False,
        ),
    )
    op.add_column(
        "message", sa.Column("text_indexed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("message", sa.Column("embedded_model", sa.String(200), nullable=True))
    op.create_index("ix_message_search_tsv", "message", ["search_tsv"], postgresql_using="gin")
    # The indexer looks for messages that still need text or embeddings.
    op.create_index(
        "ix_message_needs_text",
        "message",
        ["account_id", "received_at"],
        postgresql_where=sa.text("text_indexed_at IS NULL"),
    )
    op.execute("CREATE INDEX ix_message_subject_trgm ON message USING gin (subject gin_trgm_ops)")
    op.create_table(
        "message_text",
        sa.Column("message_id", sa.UUID(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["message.id"],
            name="fk_message_text_message_id_message",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("message_id", name="pk_message_text"),
    )
    op.create_table(
        "message_chunk",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("message_id", sa.UUID(), nullable=False),
        sa.Column("chunk", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("embedding", Vector(), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name="fk_message_chunk_account_id_account",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["message.id"],
            name="fk_message_chunk_message_id_message",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_message_chunk"),
    )
    op.create_index("ix_message_chunk_message_id", "message_chunk", ["message_id"])
    op.create_index("ix_message_chunk_account_model", "message_chunk", ["account_id", "model"])


def downgrade() -> None:
    op.drop_table("message_chunk")
    op.drop_table("message_text")
    op.execute("DROP INDEX IF EXISTS ix_message_subject_trgm")
    op.drop_index("ix_message_needs_text", table_name="message")
    op.drop_index("ix_message_search_tsv", table_name="message")
    op.drop_column("message", "embedded_model")
    op.drop_column("message", "text_indexed_at")
    op.drop_column("message", "attachment_names")
    op.drop_column("message", "search_tsv")
