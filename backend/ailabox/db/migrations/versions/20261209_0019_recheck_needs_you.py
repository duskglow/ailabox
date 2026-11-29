"""Check recent needs-reply and needs-action tags again with the stricter rules.

Open items from the last 30 days lose their tags and go back to the classifier, which
tags them again only if they still qualify (and writes their notes for Today).

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-09
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE message SET
          ai_tags = array_remove(array_remove(ai_tags, 'needs-reply'), 'needs-action'),
          ai_note = NULL,
          ai_pending = true
        WHERE ai_tags && ARRAY['needs-reply', 'needs-action']::varchar[]
          AND NOT is_answered
          AND received_at > now() - interval '30 days'
        """
    )


def downgrade() -> None:
    pass
