"""Store guideline excerpts as structured turns

Revision ID: c8d5f21a4b60
Revises: a1b6d3e82c47
Create Date: 2026-09-04 22:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c8d5f21a4b60"
down_revision: str | Sequence[str] | None = "a1b6d3e82c47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("assistant_guidelines", sa.Column("excerpt_turns", postgresql.JSONB(), nullable=True))
    op.alter_column("assistant_guidelines", "transcript_excerpt", server_default="")


def downgrade() -> None:
    op.alter_column("assistant_guidelines", "transcript_excerpt", server_default=None)
    op.drop_column("assistant_guidelines", "excerpt_turns")
