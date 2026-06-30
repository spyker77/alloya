"""Add billing indexes and invariant

Consolidates three same-session migrations into one:
  - Call composite indexes (workspace-scoped list pagination + queue / billing-usage scans)
  - CostEvent partial-unique index (one customer charge per call → idempotent per-call debit)
  - Subscription credit_balance non-negativity CHECK (money invariant; not autogen-detectable, hand-written)

Revision ID: 90ce9e0ffb50
Revises: bfb719b87a75
Create Date: 2026-06-30 06:36:46.443124

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "90ce9e0ffb50"
down_revision: str | None = "bfb719b87a75"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Call: workspace-scoped list pagination (ORDER BY created_at DESC) + queue/billing-usage scans.
    op.create_index("ix_calls_workspace_created", "calls", ["workspace_id", "created_at"], unique=False)
    op.create_index(
        "ix_calls_workspace_status_created", "calls", ["workspace_id", "status", "created_at"], unique=False
    )
    # CostEvent: one customer charge per call → the per-call debit is idempotent across handler re-finalization.
    op.create_index(
        "uq_cost_events_customer_call_charge",
        "cost_events",
        ["call_id"],
        unique=True,
        postgresql_where="category = 'customer_call_charge' AND call_id IS NOT NULL",
    )
    # Subscription: money-column non-negativity invariant. (Alembic autogenerate does NOT detect CHECK
    # constraints, which is why this op is hand-written rather than generated.)
    op.create_check_constraint("ck_subscriptions_credit_balance_nonneg", "subscriptions", "credit_balance >= 0")


def downgrade() -> None:
    op.drop_constraint("ck_subscriptions_credit_balance_nonneg", "subscriptions", type_="check")
    op.drop_index("uq_cost_events_customer_call_charge", table_name="cost_events")
    op.drop_index("ix_calls_workspace_status_created", table_name="calls")
    op.drop_index("ix_calls_workspace_created", table_name="calls")
