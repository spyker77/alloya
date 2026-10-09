"""Capture retained dial request identity

Revision ID: b8c4e2a19f60
Revises: a6b3d8f91e20
Create Date: 2026-10-09

"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "b8c4e2a19f60"
down_revision = "a6b3d8f91e20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("calls", sa.Column("dial_request", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("calls", "dial_request")
