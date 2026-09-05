"""Add do-not-call numbers

Revision ID: b9e1d4c72a35
Revises: c8d5f21a4b60
Create Date: 2026-09-05

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b9e1d4c72a35"
down_revision: str | None = "c8d5f21a4b60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "do_not_call_numbers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("phone", sa.String(length=32), nullable=False),
        sa.Column("call_id", sa.Uuid(), sa.ForeignKey("calls.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reason", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "phone", name="uq_do_not_call_workspace_phone"),
    )
    op.create_index("ix_do_not_call_numbers_workspace_id", "do_not_call_numbers", ["workspace_id"])


def downgrade() -> None:
    op.drop_index("ix_do_not_call_numbers_workspace_id", table_name="do_not_call_numbers")
    op.drop_table("do_not_call_numbers")
