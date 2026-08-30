"""Per-event refund ledger, and dunning progress split from provider retries

Revision ID: f2c9a6b41d73
Revises: d7a3f81c6b02
Create Date: 2026-08-31

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f2c9a6b41d73"
down_revision: str | Sequence[str] | None = "d7a3f81c6b02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "payment_refunds",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("amount_minor", sa.Integer(), nullable=False),
        sa.Column("provider_refund_id", sa.String(length=255), nullable=True),
        sa.Column("payment_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_payment_refunds_payment_id", "payment_refunds", ["payment_id"])
    op.execute(
        "CREATE UNIQUE INDEX ix_payment_refunds_provider_id_unique ON payment_refunds "
        "(payment_id, provider_refund_id) WHERE provider_refund_id IS NOT NULL"
    )
    op.execute(
        "INSERT INTO payment_refunds (id, created_at, updated_at, amount_minor, provider_refund_id, payment_id) "
        "SELECT gen_random_uuid(), COALESCE(refunded_at, updated_at), COALESCE(refunded_at, updated_at), "
        "refunded_amount, provider_data->'processed_refund_ids'->>0, id "
        "FROM payments WHERE refunded_amount > 0"
    )

    op.add_column(
        "subscriptions",
        sa.Column("dunning_attempts", sa.Integer(), server_default="0", nullable=False),
    )
    op.execute("UPDATE subscriptions SET dunning_attempts = retry_count WHERE retry_count > 0")

    op.add_column(
        "partner_statements",
        sa.Column("carry_in_minor", sa.Integer(), server_default="0", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("partner_statements", "carry_in_minor")
    op.drop_column("subscriptions", "dunning_attempts")
    op.drop_table("payment_refunds")
