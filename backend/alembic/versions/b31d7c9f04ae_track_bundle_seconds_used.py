"""Track bundle seconds used per subscription period

Revision ID: b31d7c9f04ae
Revises: 7979dd53a08c
Create Date: 2026-08-02 06:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b31d7c9f04ae"
down_revision: str | None = "7979dd53a08c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BACKFILL = """
    UPDATE subscriptions s
    SET period_bundle_seconds_used = COALESCE((
        SELECT SUM(c.duration)
        FROM calls c
        WHERE c.workspace_id = s.workspace_id
          AND c.status = 'COMPLETED'
          AND c.created_at >= s.current_period_start
          AND (s.current_period_end IS NULL OR c.created_at < s.current_period_end)
    ), 0)
"""


def upgrade() -> None:
    op.add_column(
        "subscriptions",
        sa.Column("period_bundle_seconds_used", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_subscriptions_period_bundle_seconds_nonneg",
        "subscriptions",
        "period_bundle_seconds_used >= 0",
    )
    op.execute(BACKFILL)


def downgrade() -> None:
    op.drop_constraint("ck_subscriptions_period_bundle_seconds_nonneg", "subscriptions", type_="check")
    op.drop_column("subscriptions", "period_bundle_seconds_used")
