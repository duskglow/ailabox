"""Score mail again with the third version of the scam checks, and keep text from pictures.

The checks now read DMARC results correctly, check mail that claims to be from you,
look at the shape of a message (a crowd of addressees, a "Re:" that replies to nothing,
only a picture) and read the text in pictures. Mail from the last three days goes back
to the language model once, so it sees the new findings.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("message_risk", sa.Column("image_text", sa.Text(), nullable=True))
    op.execute(
        "UPDATE message SET risk_pending = true FROM message_risk r "
        "WHERE r.message_id = message.id AND r.checks_version < 3 AND NOT message.risk_pending"
    )
    op.execute(
        "UPDATE message SET ai_pending = true "
        "WHERE ai_digest IS NOT NULL AND received_at > now() - interval '3 days'"
    )


def downgrade() -> None:
    op.drop_column("message_risk", "image_text")
