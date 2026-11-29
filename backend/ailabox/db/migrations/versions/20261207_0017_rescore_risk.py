"""Score messages again that were scored by the first version of the scam checks.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-07
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE message SET risk_pending = true FROM message_risk r "
        "WHERE r.message_id = message.id AND r.checks_version < 2 AND NOT message.risk_pending"
    )


def downgrade() -> None:
    pass
