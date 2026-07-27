"""Phone pool + sip trunk column

Revision ID: 3b1455ea4b96
Revises: 90ce9e0ffb50
Create Date: 2026-07-02 08:42:36.052679

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3b1455ea4b96"
down_revision: str | None = "90ce9e0ffb50"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("phone_numbers", sa.Column("sip_inbound_trunk_id", sa.String(length=100), nullable=True))
    op.add_column("phone_numbers", sa.Column("sip_dispatch_rule_id", sa.String(length=100), nullable=True))
    op.add_column("phone_numbers", sa.Column("pooled_at", sa.DateTime(timezone=True), nullable=True))
    op.alter_column("phone_numbers", "workspace_id", existing_type=sa.UUID(), nullable=True)
    op.drop_column("phone_numbers", "sip_register_required")


def downgrade() -> None:
    pooled_count = op.get_bind().execute(sa.text("SELECT COUNT(*) FROM phone_numbers WHERE status = 'POOLED'")).scalar()
    if pooled_count:
        raise RuntimeError(
            f"{pooled_count} pooled phone number(s) still exist — these are real DIDs owned at the carrier. "
            "Deprovision them at the provider before downgrading."
        )
    # Pooled rows have no workspace and cannot survive the NOT NULL restore.
    op.execute("DELETE FROM phone_numbers WHERE workspace_id IS NULL")
    op.alter_column("phone_numbers", "workspace_id", existing_type=sa.UUID(), nullable=False)
    op.add_column("phone_numbers", sa.Column("sip_register_required", sa.Boolean(), nullable=True))
    op.drop_column("phone_numbers", "pooled_at")
    op.drop_column("phone_numbers", "sip_dispatch_rule_id")
    op.drop_column("phone_numbers", "sip_inbound_trunk_id")
