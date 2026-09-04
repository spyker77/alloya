"""Record whether a trial was granted

Revision ID: a1b6d3e82c47
Revises: f3b7c2d91e48
Create Date: 2026-09-04 13:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a1b6d3e82c47"
down_revision: str | Sequence[str] | None = "f3b7c2d91e48"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "subscriptions",
        sa.Column("trial_granted", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("subscriptions", "trial_granted")
