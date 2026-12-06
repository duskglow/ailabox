"""Day View records note which language model made them.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("message_record", sa.Column("model", sa.String(120), nullable=True))


def downgrade() -> None:
    op.drop_column("message_record", "model")
