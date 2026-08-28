"""Separate usage cycle from billing period

Revision ID: d7a3f81c6b02
Revises: b8f3c05d7a41
Create Date: 2026-08-29 12:40:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d7a3f81c6b02"
down_revision: str | None = "b8f3c05d7a41"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("subscriptions", "period_debit_minor", new_column_name="cycle_debit_minor")
    op.alter_column("subscriptions", "period_bundle_seconds_used", new_column_name="cycle_bundle_seconds_used")
    op.drop_constraint("ck_subscriptions_period_bundle_seconds_nonneg", "subscriptions", type_="check")
    op.create_check_constraint(
        "ck_subscriptions_cycle_bundle_seconds_nonneg", "subscriptions", "cycle_bundle_seconds_used >= 0"
    )
    op.add_column("subscriptions", sa.Column("usage_cycle_start", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE subscriptions SET usage_cycle_start = current_period_start")
    op.alter_column("subscriptions", "usage_cycle_start", nullable=False)


def downgrade() -> None:
    op.drop_column("subscriptions", "usage_cycle_start")
    op.drop_constraint("ck_subscriptions_cycle_bundle_seconds_nonneg", "subscriptions", type_="check")
    op.alter_column("subscriptions", "cycle_bundle_seconds_used", new_column_name="period_bundle_seconds_used")
    op.alter_column("subscriptions", "cycle_debit_minor", new_column_name="period_debit_minor")
    op.create_check_constraint(
        "ck_subscriptions_period_bundle_seconds_nonneg", "subscriptions", "period_bundle_seconds_used >= 0"
    )
