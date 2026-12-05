"""Day View records: what each received message is (ailabox/ai/records.py).

Mail received in the last 30 days is queued to get a record, and scored again so the
DMARC result (now kept) is known for it. Data only: no table is rewritten.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BACKFILL_DAYS = 30


def upgrade() -> None:
    op.create_table(
        "message_record",
        sa.Column("message_id", UUID(as_uuid=True), nullable=False),
        sa.Column("account_id", UUID(as_uuid=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(16)),
        sa.Column("proposed_kind", sa.String(16)),
        sa.Column("trust", sa.String(12)),
        sa.Column("needs_you", sa.Boolean(), nullable=False),
        sa.Column("urgency", sa.String(10)),
        sa.Column("deadline", sa.Date()),
        sa.Column("entity_key", sa.String(200)),
        sa.Column("entity_label", sa.String(200)),
        sa.Column("entity_type", sa.String(40)),
        sa.Column("payload", sa.String(200)),
        sa.Column("event_state", sa.String(10)),
        sa.Column("resolves", sa.String(200)),
        sa.Column("reading", JSONB()),
        sa.Column("asks", JSONB(), nullable=False),
        sa.Column("turn", sa.String(8)),
        sa.Column("confidence", sa.Float()),
        sa.Column("judge", sa.String(20)),
        sa.Column("catalogue_version", sa.Integer()),
        sa.Column("notes", sa.Text()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["message_id"], ["message.id"], name="fk_message_record_message_id_message",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["account_id"], ["account.id"], name="fk_message_record_account_id_account",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("message_id", name="pk_message_record"),
    )  # fmt: skip
    op.create_index(
        "ix_message_record_account_received", "message_record", ["account_id", "received_at"]
    )
    op.create_index(
        "ix_message_record_account_entity", "message_record", ["account_id", "entity_key"]
    )
    op.add_column("message_risk", sa.Column("authenticated", sa.Boolean(), nullable=True))
    op.add_column(
        "message",
        sa.Column("record_pending", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index(
        "ix_message_record_pending", "message", ["account_id", "received_at"],
        postgresql_where=sa.text("record_pending"),
    )  # fmt: skip
    # Received mail from the last 30 days: not drafts, not only in Sent or Drafts.
    op.execute(
        sa.text(
            """
            UPDATE message m SET record_pending = true, risk_pending = true
            WHERE m.received_at > now() - make_interval(days => :days)
              AND NOT m.is_draft
              AND NOT (cardinality(m.mailbox_ids) > 0 AND m.mailbox_ids <@ ARRAY(
                    SELECT b.jmap_id FROM mailbox b
                    WHERE b.account_id = m.account_id AND b.role IN ('sent', 'drafts')))
            """
        ).bindparams(days=BACKFILL_DAYS)
    )


def downgrade() -> None:
    op.drop_index("ix_message_record_pending", table_name="message")
    op.drop_column("message", "record_pending")
    op.drop_column("message_risk", "authenticated")
    op.drop_index("ix_message_record_account_entity", table_name="message_record")
    op.drop_index("ix_message_record_account_received", table_name="message_record")
    op.drop_table("message_record")
