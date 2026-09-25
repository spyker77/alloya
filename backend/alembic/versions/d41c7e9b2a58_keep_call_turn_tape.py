"""Keep each call's turn tape

Revision ID: d41c7e9b2a58
Revises: f6a2d8c49b31
Create Date: 2026-09-25 12:00:00.000000

"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "d41c7e9b2a58"
down_revision = "f6a2d8c49b31"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("calls", sa.Column("turn_tape", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("calls", "turn_tape")
