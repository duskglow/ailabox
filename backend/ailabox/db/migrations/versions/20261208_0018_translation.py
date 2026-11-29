"""Each message's language, and translations kept once made.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("message", sa.Column("lang", sa.String(length=8), nullable=True))
    op.add_column(
        "message",
        sa.Column("lang_pending", sa.Boolean(), server_default="true", nullable=False),
    )
    op.create_index(
        "ix_message_lang_pending",
        "message",
        ["account_id", "received_at"],
        postgresql_where=sa.text("lang_pending AND text_indexed_at IS NOT NULL"),
    )
    op.create_table(
        "message_translation",
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("target", sa.String(length=8), nullable=False),
        sa.Column("source", sa.String(length=8), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("engine", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["message.id"],
            name="fk_message_translation_message_id_message",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("message_id", "target", name="pk_message_translation"),
    )


def downgrade() -> None:
    op.drop_table("message_translation")
    op.drop_index("ix_message_lang_pending", table_name="message")
    op.drop_column("message", "lang_pending")
    op.drop_column("message", "lang")
