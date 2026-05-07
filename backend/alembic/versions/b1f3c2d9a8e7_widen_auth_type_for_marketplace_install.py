"""widen integration_connections.auth_type for marketplace_install

Revision ID: b1f3c2d9a8e7
Revises: a382fa0eca32
Create Date: 2026-05-06 16:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b1f3c2d9a8e7"
down_revision: str | None = "a382fa0eca32"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "integration_connections",
        "auth_type",
        existing_type=sa.String(length=16),
        type_=sa.String(length=32),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.execute("UPDATE integration_connections SET auth_type = 'static_token' WHERE auth_type = 'marketplace_install'")
    op.alter_column(
        "integration_connections",
        "auth_type",
        existing_type=sa.String(length=32),
        type_=sa.String(length=16),
        existing_nullable=False,
    )
