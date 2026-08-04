"""Store the derived assistant specialty used for team routing

Revision ID: c9d2f7a41e08
Revises: a3f4e32befaf
Create Date: 2026-08-04 12:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c9d2f7a41e08"
down_revision: str | None = "a3f4e32befaf"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("assistants", sa.Column("specialty", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("assistants", "specialty")
