"""Rebalance call indexes: reconciler + retention in, four unused out

Revision ID: a3f4e32befaf
Revises: b31d7c9f04ae
Create Date: 2026-08-03 22:10:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "a3f4e32befaf"
down_revision: str | None = "b31d7c9f04ae"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_calls_status_ended", "calls", ["status", "ended_at"], unique=False)
    op.create_index("ix_calls_campaign_status", "calls", ["campaign_id", "status"], unique=False)
    op.create_index("ix_calls_created_at", "calls", ["created_at"], unique=False)

    op.drop_index("ix_calls_call_sid", table_name="calls")
    op.drop_index("ix_calls_outcome", table_name="calls")
    op.drop_index("ix_calls_fraud_risk_level", table_name="calls")
    op.drop_index("ix_messages_speaker", table_name="messages")


def downgrade() -> None:
    op.create_index("ix_messages_speaker", "messages", ["speaker"], unique=False)
    op.create_index("ix_calls_fraud_risk_level", "calls", ["fraud_risk_level"], unique=False)
    op.create_index("ix_calls_outcome", "calls", ["outcome"], unique=False)
    op.create_index("ix_calls_call_sid", "calls", ["call_sid"], unique=False)

    op.drop_index("ix_calls_created_at", table_name="calls")
    op.drop_index("ix_calls_campaign_status", table_name="calls")
    op.drop_index("ix_calls_status_ended", table_name="calls")
