"""Drop assistant auto-retry columns

Revision ID: f4c8e2a91b73
Revises: e7a3d15c4b82
Create Date: 2026-07-22 00:20:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f4c8e2a91b73"
down_revision: str | None = "e7a3d15c4b82"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("assistants", "auto_retry_enabled")
    op.drop_column("assistants", "auto_retry_max_attempts")
    op.drop_column("assistants", "auto_retry_delay_minutes")


def downgrade() -> None:
    # NOT NULL in the initial schema, so restoring needs server_default or it fails on a non-empty table.
    op.add_column(
        "assistants",
        sa.Column("auto_retry_delay_minutes", sa.Integer(), nullable=False, server_default="60"),
    )
    op.add_column(
        "assistants",
        sa.Column("auto_retry_max_attempts", sa.Integer(), nullable=False, server_default="3"),
    )
    op.add_column(
        "assistants",
        sa.Column("auto_retry_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
