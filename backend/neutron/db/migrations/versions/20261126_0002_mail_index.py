"""mail index: mailboxes, messages, sync state

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mailbox",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("jmap_id", sa.String(length=100), nullable=False),
        sa.Column("parent_jmap_id", sa.String(length=100), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=50), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("total_emails", sa.Integer(), nullable=False),
        sa.Column("unread_emails", sa.Integer(), nullable=False),
        sa.Column("total_threads", sa.Integer(), nullable=False),
        sa.Column("unread_threads", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name=op.f("fk_mailbox_account_id_account"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mailbox")),
    )
    op.create_index(
        "uq_mailbox_account_id_jmap_id", "mailbox", ["account_id", "jmap_id"], unique=True
    )
    op.create_table(
        "message",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("jmap_id", sa.String(length=100), nullable=False),
        sa.Column("thread_jmap_id", sa.String(length=100), nullable=False),
        sa.Column("blob_id", sa.String(length=200), nullable=False),
        sa.Column("mailbox_ids", postgresql.ARRAY(sa.String(length=100)), nullable=False),
        sa.Column("keywords", postgresql.ARRAY(sa.String(length=100)), nullable=False),
        sa.Column("is_seen", sa.Boolean(), nullable=False),
        sa.Column("is_flagged", sa.Boolean(), nullable=False),
        sa.Column("is_draft", sa.Boolean(), nullable=False),
        sa.Column("is_answered", sa.Boolean(), nullable=False),
        sa.Column("message_id_header", sa.Text(), nullable=True),
        sa.Column("in_reply_to", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("references", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("from", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("to", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("cc", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("bcc", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reply_to", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("preview", sa.Text(), nullable=False),
        sa.Column("has_attachment", sa.Boolean(), nullable=False),
        sa.Column("list_id", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name=op.f("fk_message_account_id_account"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_message")),
    )
    op.create_index(
        "ix_message_account_received", "message", ["account_id", "received_at", "id"], unique=False
    )
    op.create_index(
        "ix_message_account_thread", "message", ["account_id", "thread_jmap_id"], unique=False
    )
    op.create_index(
        "ix_message_mailbox_ids", "message", ["mailbox_ids"], unique=False, postgresql_using="gin"
    )
    op.create_index(
        "uq_message_account_id_jmap_id", "message", ["account_id", "jmap_id"], unique=True
    )
    op.create_table(
        "sync_state",
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("data_type", sa.String(length=50), nullable=False),
        sa.Column("state", sa.String(length=200), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["account.id"],
            name=op.f("fk_sync_state_account_id_account"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("account_id", "data_type", name=op.f("pk_sync_state")),
    )
    op.add_column("account", sa.Column("jmap_account_id", sa.String(length=100), nullable=True))
    op.add_column("account", sa.Column("email_address", sa.String(length=320), nullable=True))


def downgrade() -> None:
    op.drop_column("account", "email_address")
    op.drop_column("account", "jmap_account_id")
    op.drop_table("sync_state")
    op.drop_index("uq_message_account_id_jmap_id", table_name="message")
    op.drop_index("ix_message_mailbox_ids", table_name="message", postgresql_using="gin")
    op.drop_index("ix_message_account_thread", table_name="message")
    op.drop_index("ix_message_account_received", table_name="message")
    op.drop_table("message")
    op.drop_index("uq_mailbox_account_id_jmap_id", table_name="mailbox")
    op.drop_table("mailbox")
