"""Version billing plans

Revision ID: c4e7a2b91f60
Revises: a9d4f1c82e57
Create Date: 2026-08-28 18:40:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4e7a2b91f60"
down_revision: str | None = "a9d4f1c82e57"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("billing_plans", sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
    op.alter_column("billing_plans", "version", server_default=None)
    op.add_column("billing_plans", sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.alter_column("billing_plans", "is_current", server_default=None)

    op.drop_index("ix_billing_plans_slug", table_name="billing_plans")
    op.create_index("ix_billing_plans_slug", "billing_plans", ["slug"], unique=False)
    op.create_unique_constraint("uq_billing_plans_slug_version", "billing_plans", ["slug", "version"])
    op.create_index(
        "uq_billing_plans_one_current_version",
        "billing_plans",
        ["slug"],
        unique=True,
        postgresql_where=sa.text("is_current"),
    )


def downgrade() -> None:
    op.drop_index("uq_billing_plans_one_current_version", table_name="billing_plans")
    op.drop_constraint("uq_billing_plans_slug_version", "billing_plans", type_="unique")
    op.drop_index("ix_billing_plans_slug", table_name="billing_plans")
    op.create_index("ix_billing_plans_slug", "billing_plans", ["slug"], unique=True)
    op.drop_column("billing_plans", "is_current")
    op.drop_column("billing_plans", "version")
