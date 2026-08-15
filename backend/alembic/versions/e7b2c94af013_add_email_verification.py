"""Add email verification timestamp and the wallet ledger

Revision ID: e7b2c94af013
Revises: d5e81a0c37b2
Create Date: 2026-08-12

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e7b2c94af013"
down_revision: str | Sequence[str] | None = "d5e81a0c37b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE users SET email_verified_at = created_at")

    op.create_table(
        "balance_entries",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("delta_minor", sa.BigInteger(), nullable=False),
        sa.Column("balance_after", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.String(length=64), nullable=False),
        sa.Column("currency", sa.String(length=64), nullable=False),
        sa.Column("shortfall_minor", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("detail", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("subscription_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["subscription_id"], ["subscriptions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_balance_entries_workspace_id", "balance_entries", ["workspace_id"])
    op.create_index("ix_balance_entries_subscription_id", "balance_entries", ["subscription_id"])
    op.create_index("ix_balance_entries_reason", "balance_entries", ["reason"])
    op.execute(
        """
        INSERT INTO balance_entries (workspace_id, subscription_id, delta_minor, balance_after, reason, currency)
        SELECT workspace_id, id, credit_balance, credit_balance, 'TOPUP', 'RUB'
        FROM subscriptions WHERE credit_balance <> 0
        """
    )


def downgrade() -> None:
    op.drop_table("balance_entries")
    op.drop_column("users", "email_verified_at")
