"""Scam scores for every message, notes for the Today briefing, and the briefing itself.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME_SQL = r"""lower(regexp_replace(btrim(coalesce("from"->0->>'name', '')), '\s+', ' ', 'g'))"""


def upgrade() -> None:
    op.add_column("message", sa.Column("ai_digest", sa.Text(), nullable=True))
    # Every existing message waits for the scam checks (a constant default: no rewrite).
    op.add_column(
        "message",
        sa.Column("risk_pending", sa.Boolean(), server_default="true", nullable=False),
    )
    op.create_index(
        "ix_message_risk_pending",
        "message",
        ["account_id", "received_at"],
        postgresql_where=sa.text("risk_pending"),
    )
    op.create_index(
        "ix_message_account_sender_name",
        "message",
        ["account_id", sa.text(NAME_SQL)],
    )
    op.create_table(
        "message_risk",
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("level", sa.String(length=12), nullable=False),
        sa.Column("reasons", postgresql.JSONB(), nullable=False),
        sa.Column("checks_version", sa.Integer(), nullable=False),
        sa.Column("model_score", sa.Float(), nullable=True),
        sa.Column("scored_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["message.id"],
            name="fk_message_risk_message_id_message",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name="fk_message_risk_account_id_account",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("message_id", name="pk_message_risk"),
    )
    op.create_index(
        "ix_message_risk_flagged",
        "message_risk",
        ["account_id", "level"],
        postgresql_where=sa.text("level <> 'ok'"),
    )
    op.create_table(
        "brief",
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("tz", sa.String(length=64), nullable=False),
        sa.Column("content", postgresql.JSONB(), nullable=True),
        sa.Column("source_hash", sa.String(length=64), nullable=True),
        sa.Column("model", sa.String(length=200), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("previous_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name="fk_brief_account_id_account",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("account_id", "day", name="pk_brief"),
    )


def downgrade() -> None:
    op.drop_table("brief")
    op.drop_index("ix_message_risk_flagged", table_name="message_risk")
    op.drop_table("message_risk")
    op.drop_index("ix_message_account_sender_name", table_name="message")
    op.drop_index("ix_message_risk_pending", table_name="message")
    op.drop_column("message", "risk_pending")
    op.drop_column("message", "ai_digest")
