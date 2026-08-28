"""Store partner tier

Revision ID: b8f3c05d7a41
Revises: c4e7a2b91f60
Create Date: 2026-08-29 09:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8f3c05d7a41"
down_revision: str | None = "c4e7a2b91f60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("UPDATE partner_statements SET tier = upper(tier) WHERE tier <> upper(tier)")
    op.add_column("workspaces", sa.Column("partner_tier", sa.String(length=32), nullable=True))
    op.add_column("workspaces", sa.Column("partner_tier_below_since", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        """
        UPDATE workspaces w
        SET partner_tier = latest.tier
        FROM (
            SELECT DISTINCT ON (partner_workspace_id) partner_workspace_id, tier
            FROM partner_statements
            ORDER BY partner_workspace_id, period_start DESC,
                     CASE tier WHEN 'STRATEGIST' THEN 3 WHEN 'INTEGRATOR' THEN 2 ELSE 1 END DESC
        ) AS latest
        WHERE latest.partner_workspace_id = w.id
        """
    )


def downgrade() -> None:
    op.drop_column("workspaces", "partner_tier_below_since")
    op.drop_column("workspaces", "partner_tier")
    op.execute("UPDATE partner_statements SET tier = lower(tier) WHERE tier <> lower(tier)")
