"""Senders: each message's sender as indexed columns, and decisions per sender.

Adding the generated columns rewrites the message table once; on a large mailbox that
takes a little while, during which the table is locked.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SENDER_EMAIL_SQL = "lower(btrim(coalesce(\"from\"->0->>'email', '')))"
SENDER_DOMAIN_SQL = f"split_part({SENDER_EMAIL_SQL}, '@', 2)"


def upgrade() -> None:
    op.add_column(
        "message",
        sa.Column(
            "sender_email", sa.Text(), sa.Computed(SENDER_EMAIL_SQL, persisted=True), nullable=False
        ),
    )
    op.add_column(
        "message",
        sa.Column(
            "sender_domain",
            sa.Text(),
            sa.Computed(SENDER_DOMAIN_SQL, persisted=True),
            nullable=False,
        ),
    )
    op.create_index("ix_message_account_sender_domain", "message", ["account_id", "sender_domain"])
    op.create_index("ix_message_account_sender_email", "message", ["account_id", "sender_email"])
    op.create_table(
        "sender_decision",
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("key", sa.String(320), nullable=False),
        sa.Column("decision", sa.String(10), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("category", sa.String(20), nullable=True),
        sa.Column("category_reason", sa.Text(), nullable=True),
        sa.Column("category_pending", sa.Boolean(), nullable=False),
        sa.Column("categorized_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name="fk_sender_decision_account_id_account",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("account_id", "key", name="pk_sender_decision"),
    )
    op.create_index(
        "ix_sender_decision_pending",
        "sender_decision",
        ["account_id"],
        postgresql_where=sa.text("category_pending"),
    )


def downgrade() -> None:
    op.drop_table("sender_decision")
    op.drop_index("ix_message_account_sender_email", table_name="message")
    op.drop_index("ix_message_account_sender_domain", table_name="message")
    op.drop_column("message", "sender_domain")
    op.drop_column("message", "sender_email")
