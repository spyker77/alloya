"""Drop assistant call-behavior columns

Turn-taking and call-length are server-side constants now (call_helpers/constants.py): the tradeoffs need a
false-cutoff rate nobody has measured, so they were never the customer's to set. One fleet-wide VAD value also
keeps every session.update push identical, which is what makes the mid-turn VAD-corruption landmine unreachable.

Revision ID: a4f7c21d8e93
Revises: 3b1455ea4b96
Create Date: 2026-07-16 18:20:11.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a4f7c21d8e93"
down_revision: str | None = "3b1455ea4b96"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("assistants", "vad_mode")
    op.drop_column("assistants", "silence_timeout_seconds")
    op.drop_column("assistants", "max_duration_seconds")


def downgrade() -> None:
    # Restores the columns at their old defaults — per-assistant values chosen before the drop are not recoverable.
    op.add_column("assistants", sa.Column("max_duration_seconds", sa.Integer(), nullable=False, server_default="300"))
    op.add_column("assistants", sa.Column("silence_timeout_seconds", sa.Integer(), nullable=False, server_default="30"))
    op.add_column("assistants", sa.Column("vad_mode", sa.String(length=64), nullable=False, server_default="medium"))
