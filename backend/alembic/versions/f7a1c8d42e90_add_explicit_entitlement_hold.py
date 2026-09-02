"""Add explicit entitlement hold

Revision ID: f7a1c8d42e90
Revises: e5d2c7a91b40
Create Date: 2026-09-01

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f7a1c8d42e90"
down_revision: str | None = "e5d2c7a91b40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("subscriptions", sa.Column("entitlement_hold_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "subscriptions",
        sa.Column(
            "entitlement_hold_reason",
            sa.Enum(
                "CHARGE_OUTCOME_UNKNOWN",
                name="entitlementholdreasonenum",
                native_enum=False,
                length=64,
            ),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        "ck_subscriptions_entitlement_hold_complete",
        "subscriptions",
        "(entitlement_hold_until IS NULL) = (entitlement_hold_reason IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_subscriptions_entitlement_hold_complete", "subscriptions", type_="check")
    op.drop_column("subscriptions", "entitlement_hold_reason")
    op.drop_column("subscriptions", "entitlement_hold_until")
