"""Snooze, send later and account preferences.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "account",
        sa.Column("preferences", postgresql.JSONB(), server_default="{}", nullable=False),
    )
    op.create_table(
        "snooze",
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("thread_jmap_id", sa.String(100), nullable=False),
        sa.Column("wake_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"], ["account.id"], name="fk_snooze_account_id_account", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("account_id", "thread_jmap_id", name="pk_snooze"),
    )
    op.create_index("ix_snooze_wake_at", "snooze", ["wake_at"])
    op.create_table(
        "scheduled_send",
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("submission_id", sa.String(100), nullable=False),
        sa.Column("email_jmap_id", sa.String(100), nullable=False),
        sa.Column("thread_jmap_id", sa.String(100), nullable=False),
        sa.Column("send_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name="fk_scheduled_send_account_id_account",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("account_id", "submission_id", name="pk_scheduled_send"),
    )
    op.create_index("ix_scheduled_send_send_at", "scheduled_send", ["send_at"])


def downgrade() -> None:
    op.drop_table("scheduled_send")
    op.drop_table("snooze")
    op.drop_column("account", "preferences")
