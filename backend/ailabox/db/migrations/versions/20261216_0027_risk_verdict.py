"""Your verdict on a message's scam score: "scam" or "ok".

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("message_risk", sa.Column("verdict", sa.String(8), nullable=True))
    op.add_column(
        "message_risk", sa.Column("verdict_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("message_risk", "verdict_at")
    op.drop_column("message_risk", "verdict")
