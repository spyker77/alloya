"""Add pending external deletions

Revision ID: d4f8a1c93e27
Revises: b7e3d9c41a52
Create Date: 2026-09-03 13:21:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4f8a1c93e27"
down_revision: str | Sequence[str] | None = "b7e3d9c41a52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pending_external_deletions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("reference", sa.String(length=512), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("alerted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("kind", "reference", name="uq_pending_external_deletions_kind_reference"),
    )
    op.create_index(
        "ix_pending_external_deletions_workspace_id", "pending_external_deletions", ["workspace_id"], unique=False
    )
    op.create_index(
        "ix_pending_external_deletions_next_attempt_at",
        "pending_external_deletions",
        ["next_attempt_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_pending_external_deletions_next_attempt_at", table_name="pending_external_deletions")
    op.drop_index("ix_pending_external_deletions_workspace_id", table_name="pending_external_deletions")
    op.drop_table("pending_external_deletions")
