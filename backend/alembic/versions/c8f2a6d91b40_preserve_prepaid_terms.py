"""Preserve prepaid terms and message action outcomes.

Revision ID: c8f2a6d91b40
Revises: a4c9e2b71f38
Create Date: 2026-09-09 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c8f2a6d91b40"
down_revision: str | Sequence[str] | None = "a4c9e2b71f38"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("subscriptions", sa.Column("previous_plan_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_subscriptions_previous_plan_id_billing_plans",
        "subscriptions",
        "billing_plans",
        ["previous_plan_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.add_column("messages", sa.Column("action_outcome", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.execute("UPDATE messages SET kind = 'INTERNAL' WHERE kind = 'ACTION'")
    op.drop_column("messages", "action_outcome")
    op.drop_constraint("fk_subscriptions_previous_plan_id_billing_plans", "subscriptions", type_="foreignkey")
    op.drop_column("subscriptions", "previous_plan_id")
