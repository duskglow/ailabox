"""Forget keys learned from mail that were bound to more than one address.

Keys and certificates learned from mail are now bound only to the address they came
from. Earlier ones were bound to every address they listed; they're removed and are
learned again, correctly, the next time their sender writes. Keys you generated or
imported, and certificates you trusted, are kept.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "DELETE FROM pgp_key WHERE NOT own AND source IN ('autocrypt', 'wkd') "
        "AND cardinality(emails) > 1"
    )
    op.execute(
        "DELETE FROM smime_cert WHERE NOT own AND NOT trusted AND source = 'message' "
        "AND cardinality(emails) > 1"
    )


def downgrade() -> None:
    pass  # nothing to restore: the keys are learned again from mail
