"""Drop saved-card custody: payment_methods + auto-reload

Revision ID: d92b4c7e1a05
Revises: a4f7c21d8e93
Create Date: 2026-07-17 21:40:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d92b4c7e1a05"
down_revision: str | None = "a4f7c21d8e93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("subscriptions", sa.Column("low_balance_notified_at", sa.DateTime(timezone=True), nullable=True))

    op.drop_column("subscriptions", "auto_reload_enabled")
    op.drop_column("subscriptions", "auto_reload_threshold_minor")
    op.drop_column("subscriptions", "auto_reload_amount_minor")

    op.drop_index("ix_payment_methods_workspace_id", table_name="payment_methods")
    op.drop_table("payment_methods")


def downgrade() -> None:
    op.create_table(
        "payment_methods",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payment_provider", sa.String(length=64), nullable=False),
        sa.Column("provider_token_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("encryption_key_version", sa.Integer(), nullable=False),
        sa.Column("card_last_four", sa.String(length=4), nullable=True),
        sa.Column("card_brand", sa.String(length=50), nullable=True),
        sa.Column("card_expiry_month", sa.Integer(), nullable=True),
        sa.Column("card_expiry_year", sa.Integer(), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_payment_methods_workspace_id", "payment_methods", ["workspace_id"])

    # Tokens are NOT restorable: the ciphertext is gone. A downgrade gives back the shape, never the credentials.
    op.add_column("subscriptions", sa.Column("auto_reload_amount_minor", sa.Integer(), nullable=True))
    op.add_column("subscriptions", sa.Column("auto_reload_threshold_minor", sa.Integer(), nullable=True))
    op.add_column(
        "subscriptions",
        sa.Column("auto_reload_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.drop_column("subscriptions", "low_balance_notified_at")
