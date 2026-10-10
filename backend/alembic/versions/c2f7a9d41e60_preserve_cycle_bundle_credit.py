"""Preserve funded usage-cycle bundle credit

Revision ID: c2f7a9d41e60
Revises: b8c4e2a19f60
Create Date: 2026-10-10

"""

import sqlalchemy as sa

from alembic import op

revision = "c2f7a9d41e60"
down_revision = "b8c4e2a19f60"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "subscriptions",
        sa.Column("cycle_bundle_credit_seconds", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_subscriptions_bundle_credit_nonneg", "subscriptions", "cycle_bundle_credit_seconds >= 0"
    )


def downgrade() -> None:
    op.execute("LOCK TABLE subscriptions IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM subscriptions WHERE cycle_bundle_credit_seconds <> 0) THEN
                RAISE EXCEPTION 'Cycle allowance credit exists; preserve and reconcile it before downgrading';
            END IF;
        END $$
        """
    )
    op.drop_constraint("ck_subscriptions_bundle_credit_nonneg", "subscriptions", type_="check")
    op.drop_column("subscriptions", "cycle_bundle_credit_seconds")
