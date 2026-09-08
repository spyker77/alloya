"""Schedule plan downgrades to the period end

Revision ID: f2a8c31d5e07
Revises: e9c4b7a16d32
Create Date: 2026-09-08 09:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f2a8c31d5e07"
down_revision: str | Sequence[str] | None = "e9c4b7a16d32"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("subscriptions", sa.Column("pending_plan_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_subscriptions_pending_plan_id_billing_plans",
        "subscriptions",
        "billing_plans",
        ["pending_plan_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint("fk_subscriptions_pending_plan_id_billing_plans", "subscriptions", type_="foreignkey")
    op.drop_column("subscriptions", "pending_plan_id")
