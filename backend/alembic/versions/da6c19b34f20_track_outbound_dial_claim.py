"""Track outbound dial ownership

Revision ID: da6c19b34f20
Revises: c2f7a9d41e60
Create Date: 2026-11-14

"""

import sqlalchemy as sa

from alembic import op

revision = "da6c19b34f20"
down_revision = "c2f7a9d41e60"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("calls", sa.Column("dial_claimed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("calls", "dial_claimed_at")
