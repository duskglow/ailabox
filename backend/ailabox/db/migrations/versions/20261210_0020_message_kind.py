"""Keep what kind of mail the language model took each message for.

Today leaves newsletters, marketing and surveys out of its summary by it. Mail from the
last three days that the model has already read goes back to it once, to get a kind.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("message", sa.Column("ai_kind", sa.String(20), nullable=True))
    op.execute(
        """
        UPDATE message SET ai_pending = true
        WHERE ai_digest IS NOT NULL
          AND received_at > now() - interval '3 days'
        """
    )


def downgrade() -> None:
    op.drop_column("message", "ai_kind")
