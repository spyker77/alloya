"""Drop annual billing

Annual was never sold: no subscription or payment row has ever carried YEARLY, so
`billing_interval` records nothing the service period bounds do not already record.
The downgrade restores the structure, not the prices.

Revision ID: a4c9e2b71f38
Revises: f2a8c31d5e07
Create Date: 2026-09-08 15:05:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a4c9e2b71f38"
down_revision: str | Sequence[str] | None = "f2a8c31d5e07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BILLING_INTERVAL = sa.Enum("MONTHLY", "YEARLY", name="billingintervalenum", native_enum=False, length=64)


def upgrade() -> None:
    op.drop_column("billing_plans", "yearly_price")
    op.drop_column("subscriptions", "billing_interval")
    op.drop_column("payments", "billing_interval")


def downgrade() -> None:
    op.add_column("billing_plans", sa.Column("yearly_price", sa.Integer(), nullable=False, server_default="0"))
    op.alter_column("billing_plans", "yearly_price", server_default=None)
    op.add_column(
        "subscriptions",
        sa.Column("billing_interval", BILLING_INTERVAL, nullable=False, server_default="MONTHLY"),
    )
    op.alter_column("subscriptions", "billing_interval", server_default=None)
    op.add_column("payments", sa.Column("billing_interval", BILLING_INTERVAL, nullable=True))
