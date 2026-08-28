"""Add subscription provider token

Revision ID: a9d4f1c82e57
Revises: f3a17c60d894
Create Date: 2026-08-27 19:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a9d4f1c82e57"
down_revision: str | None = "f3a17c60d894"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Opaque token only — PAN and expiry stay with the provider (drop_card_custody stands).
    op.add_column("subscriptions", sa.Column("provider_token", sa.String(length=255), nullable=True))


def downgrade() -> None:
    op.drop_column("subscriptions", "provider_token")
