"""Drop assistant llm_model and language columns

Revision ID: e7a3d15c4b82
Revises: d92b4c7e1a05
Create Date: 2026-07-21 20:05:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e7a3d15c4b82"
down_revision: str | None = "d92b4c7e1a05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("assistants", "llm_model")
    op.drop_column("assistants", "language")


def downgrade() -> None:
    # Restores both at the only values prod ever held; per-assistant choices are not recoverable.
    op.add_column("assistants", sa.Column("language", sa.String(length=64), nullable=False, server_default="RU"))
    op.add_column(
        "assistants",
        sa.Column("llm_model", sa.String(length=100), nullable=False, server_default="speech-realtime-260528"),
    )
