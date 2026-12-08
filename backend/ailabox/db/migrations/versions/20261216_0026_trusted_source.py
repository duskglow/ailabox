"""Scam checks note mail from your own systems (trusted networks and domains).

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("message_risk", sa.Column("trusted_source", sa.String(12), nullable=True))


def downgrade() -> None:
    op.drop_column("message_risk", "trusted_source")
