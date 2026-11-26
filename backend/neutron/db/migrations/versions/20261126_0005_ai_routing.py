"""AI routing: label suggestions, per-label settings, AI tags.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "message", sa.Column("ai_pending", sa.Boolean(), server_default="false", nullable=False)
    )
    op.add_column(
        "message",
        sa.Column("ai_tags", postgresql.ARRAY(sa.String(50)), server_default="{}", nullable=False),
    )
    op.add_column("message", sa.Column("ai_note", sa.Text(), nullable=True))
    op.create_index(
        "ix_message_ai_pending",
        "message",
        ["account_id"],
        postgresql_where=sa.text("ai_pending"),
    )
    op.create_index("ix_message_ai_tags", "message", ["ai_tags"], postgresql_using="gin")
    op.create_table(
        "suggestion",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("message_id", sa.UUID(), nullable=False),
        sa.Column("mailbox_id", sa.UUID(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name="fk_suggestion_account_id_account",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["message.id"],
            name="fk_suggestion_message_id_message",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["mailbox_id"],
            ["mailbox.id"],
            name="fk_suggestion_mailbox_id_mailbox",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_suggestion"),
    )
    op.create_index("ix_suggestion_message_id", "suggestion", ["message_id"])
    op.create_index("ix_suggestion_mailbox_id", "suggestion", ["mailbox_id"])
    op.create_index("ix_suggestion_account_status", "suggestion", ["account_id", "status"])
    op.create_index(
        "uq_suggestion_message_mailbox", "suggestion", ["message_id", "mailbox_id"], unique=True
    )
    op.create_table(
        "label_setting",
        sa.Column("mailbox_id", sa.UUID(), nullable=False),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("suggest", sa.Boolean(), nullable=False),
        sa.Column("auto_apply_at", sa.Float(), nullable=True),
        sa.ForeignKeyConstraint(
            ["mailbox_id"],
            ["mailbox.id"],
            name="fk_label_setting_mailbox_id_mailbox",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name="fk_label_setting_account_id_account",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("mailbox_id", name="pk_label_setting"),
    )


def downgrade() -> None:
    op.drop_table("label_setting")
    op.drop_table("suggestion")
    op.drop_index("ix_message_ai_tags", table_name="message")
    op.drop_index("ix_message_ai_pending", table_name="message")
    op.drop_column("message", "ai_note")
    op.drop_column("message", "ai_tags")
    op.drop_column("message", "ai_pending")
