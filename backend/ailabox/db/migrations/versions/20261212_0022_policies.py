"""Policies: what administrators decide for everyone (ailabox/policy.py).

The AI switches and the languages you read were server-wide settings. They become
preferences each user may choose, defaulting to what was set before, so nothing changes
until someone chooses otherwise. Data only: no table is rewritten.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Policy key, the instance_setting row and field it took its value from.
CARRIED = [
    ("ai.read_mail", "ai_settings", "llm_classification"),
    ("ai.suggest_labels", "ai_settings", "suggest_labels"),
    ("ai.today_briefing", "ai_settings", "today_briefing"),
    ("ai.today_hide_scams", "ai_settings", "today_hide_scams"),
    ("translate.read_languages", "translation", "read_languages"),
]


def upgrade() -> None:
    op.create_table(
        "policy",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("key", sa.String(100), nullable=False),
        sa.Column("scope", sa.String(10), nullable=False),
        sa.Column("scope_id", UUID(as_uuid=True), nullable=True),
        sa.Column("value", JSONB(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", UUID(as_uuid=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["user.id"], name="fk_policy_updated_by_user", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_policy"),
    )
    op.create_index(
        "uq_policy_key_scope_everyone", "policy", ["key", "scope"], unique=True,
        postgresql_where=sa.text("scope_id IS NULL"),
    )  # fmt: skip
    op.create_index(
        "uq_policy_key_scope_id", "policy", ["key", "scope", "scope_id"], unique=True,
        postgresql_where=sa.text("scope_id IS NOT NULL"),
    )  # fmt: skip
    # Settings saved in the app become each user's default. Without a saved value, the
    # configuration file's still applies (it's the built-in default).
    for key, row, field in CARRIED:
        op.execute(
            sa.text(
                "INSERT INTO policy (id, key, scope, value, updated_at) "
                "SELECT gen_random_uuid(), :key, 'all', "
                "jsonb_build_object('mode', 'user', 'default', value -> :field), now() "
                "FROM instance_setting WHERE key = :row AND value ? :field"
            ).bindparams(key=key, row=row, field=field)
        )


def downgrade() -> None:
    op.drop_index("uq_policy_key_scope_id", table_name="policy")
    op.drop_index("uq_policy_key_scope_everyone", table_name="policy")
    op.drop_table("policy")
