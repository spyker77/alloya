"""Harden financial history

Revision ID: e9c4b7a16d32
Revises: d4f2a71c8e93
Create Date: 2026-09-07 01:42:34.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e9c4b7a16d32"
down_revision: str | Sequence[str] | None = "d4f2a71c8e93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DETACHED_REFERENCES = (
    ("payments", "workspace_id", "workspaces", "CASCADE"),
    ("payments", "subscription_id", "subscriptions", "SET NULL"),
    ("invoices", "workspace_id", "workspaces", "CASCADE"),
    ("invoices", "subscription_id", "subscriptions", "SET NULL"),
    ("balance_entries", "workspace_id", "workspaces", "CASCADE"),
    ("balance_entries", "subscription_id", "subscriptions", "CASCADE"),
    ("partner_statements", "partner_workspace_id", "workspaces", "CASCADE"),
)

WIDENED_MONEY_COLUMNS = (
    ("subscriptions", "credit_balance"),
    ("subscriptions", "cycle_debit_minor"),
    ("subscriptions", "spend_cap"),
    ("payments", "amount"),
    ("payments", "refunded_amount"),
    ("payment_refunds", "amount_minor"),
    ("partner_statements", "gross_commission"),
    ("partner_statements", "carry_in_minor"),
    ("partner_statements", "paid_amount"),
)


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("partner_closed_through", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        """
        UPDATE workspaces AS workspace SET partner_closed_through = closed.through
        FROM (
            SELECT partner_workspace_id, max(period_end) AS through
            FROM partner_statements GROUP BY partner_workspace_id
        ) AS closed
        WHERE workspace.id = closed.partner_workspace_id
        """
    )
    op.add_column("phone_numbers", sa.Column("rental_reservation_id", sa.Uuid(), nullable=True))
    op.add_column("phone_numbers", sa.Column("rental_anchor_day", sa.Integer(), nullable=True))
    op.execute(
        """
        UPDATE phone_numbers
        SET rental_anchor_day = extract(day FROM COALESCE(last_charged_at, next_charged_at))::int
        WHERE next_charged_at IS NOT NULL
        """
    )
    for table, column in WIDENED_MONEY_COLUMNS:
        op.alter_column(table, column, existing_type=sa.Integer(), type_=sa.BigInteger())
    op.add_column("subscriptions", sa.Column("usage_anchor_day", sa.Integer(), nullable=True))
    op.add_column("subscriptions", sa.Column("funding_payment_id", sa.Uuid(), nullable=True))
    op.add_column("subscriptions", sa.Column("access_suspended_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE subscriptions SET usage_anchor_day = billing_anchor_day")

    op.add_column("payments", sa.Column("received_amount", sa.BigInteger(), nullable=True))
    op.add_column("payments", sa.Column("wallet_credit_minor", sa.BigInteger(), nullable=False, server_default="0"))
    op.add_column(
        "payments", sa.Column("reconciliation_required", sa.Boolean(), nullable=False, server_default="false")
    )
    op.add_column("payments", sa.Column("service_period_start", sa.DateTime(timezone=True), nullable=True))
    op.add_column("payments", sa.Column("service_period_end", sa.DateTime(timezone=True), nullable=True))
    op.add_column("payments", sa.Column("partner_workspace_id", sa.Uuid(), nullable=True))
    op.create_index("ix_payments_partner_workspace_id", "payments", ["partner_workspace_id"])

    op.execute(
        """
        CREATE SEQUENCE payment_order_reference_seq AS bigint
        MINVALUE 1000000000000 MAXVALUE 9999999999999 NO CYCLE
        """
    )
    op.execute(
        """
        SELECT setval(
            'payment_order_reference_seq',
            GREATEST(
                MAX(CASE WHEN provider_data->>'invoice_number' ~ '^[0-9]{13}$'
                    THEN (provider_data->>'invoice_number')::bigint END),
                MAX(CASE WHEN provider_data->>'order_ref' ~ '^[0-9]{13}$'
                    THEN (provider_data->>'order_ref')::bigint END),
                floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint
            ),
            true
        )
        FROM payments
        """
    )

    op.execute(
        """
        WITH cash AS (
            SELECT id,
                CASE WHEN provider_data->>'amount_paid' ~ '^[0-9]{1,10}$'
                    THEN (provider_data->>'amount_paid')::bigint END AS amount_paid,
                COALESCE(provider_data ? 'amount_paid', false) AS has_amount_paid
            FROM payments
            WHERE status = 'SUCCEEDED' OR refunded_amount > 0
        )
        UPDATE payments AS payment
        SET received_amount = CASE
            WHEN cash.amount_paid >= 0 THEN cash.amount_paid
            WHEN NOT cash.has_amount_paid
                AND payment.payment_provider IN ('CLOUDPAYMENTS', 'BEPAID')
                AND payment.amount >= 0 THEN payment.amount
            END
        FROM cash
        WHERE payment.id = cash.id
        """
    )
    op.execute(
        """
        WITH credits AS (
            SELECT payment.id, sum(entry.delta_minor) AS credited
            FROM payments AS payment
            JOIN balance_entries AS entry ON entry.detail->>'payment_id' = payment.id::text
                AND entry.workspace_id = payment.workspace_id
                AND entry.currency = payment.currency
            WHERE entry.reason = 'TOPUP' AND entry.delta_minor > 0
            GROUP BY payment.id
        )
        UPDATE payments AS payment SET wallet_credit_minor = credits.credited::bigint
        FROM credits
        WHERE payment.id = credits.id AND credits.credited BETWEEN 0 AND 9223372036854775807
        """
    )
    op.execute(
        """
        UPDATE payments AS payment SET received_amount = entry.delta_minor
        FROM balance_entries AS entry
        WHERE payment.received_amount IS NULL
            AND NOT COALESCE(payment.provider_data ? 'amount_paid', false)
            AND (payment.status = 'SUCCEEDED' OR payment.refunded_amount > 0)
            AND payment.payment_provider IN ('TBANK_BUSINESS', 'TOCHKA_BUSINESS')
            AND payment.plan_id IS NULL
            AND entry.detail->>'payment_id' = payment.id::text
            AND entry.workspace_id = payment.workspace_id
            AND entry.currency = payment.currency
            AND entry.reason = 'TOPUP'
            AND entry.delta_minor > 0 AND entry.delta_minor < payment.amount
            AND NOT EXISTS (
                SELECT 1 FROM balance_entries AS other
                WHERE other.id <> entry.id AND other.detail->>'payment_id' = payment.id::text
                    AND other.reason = 'TOPUP' AND other.delta_minor > 0
            )
        """
    )
    op.execute(
        """
        UPDATE payments AS payment
        SET service_period_start = invoice.period_start, service_period_end = invoice.period_end
        FROM invoices AS invoice
        WHERE invoice.payment_id = payment.id
            AND payment.plan_id IS NOT NULL
            AND (payment.status = 'SUCCEEDED' OR payment.refunded_amount > 0)
            AND invoice.workspace_id = payment.workspace_id
            AND invoice.subscription_id IS NOT DISTINCT FROM payment.subscription_id
            AND invoice.currency = payment.currency AND invoice.status = 'FINALIZED'
            AND invoice.period_end > invoice.period_start
            AND invoice.line_items @> '[{"type": "subscription"}]'::jsonb
            AND NOT EXISTS (
                SELECT 1 FROM invoices AS other
                WHERE other.payment_id = payment.id AND other.id <> invoice.id
            )
        """
    )
    op.execute(
        """
        UPDATE payments AS payment SET partner_workspace_id = workspace.partner_id
        FROM workspaces AS workspace
        WHERE payment.workspace_id = workspace.id AND workspace.partner_id IS NOT NULL
        """
    )
    op.execute(
        """
        WITH funding AS (
            SELECT subscription.id, (array_agg(payment.id))[1] AS payment_id
            FROM subscriptions AS subscription
            JOIN payments AS payment ON payment.subscription_id = subscription.id
                AND payment.workspace_id = subscription.workspace_id
                AND payment.service_period_start = subscription.current_period_start
                AND payment.service_period_end = subscription.current_period_end
            WHERE payment.status = 'SUCCEEDED' AND payment.refunded_amount < payment.amount
                AND subscription.status IN ('ACTIVE', 'PAST_DUE')
            GROUP BY subscription.id HAVING count(*) = 1
        )
        UPDATE subscriptions AS subscription SET funding_payment_id = funding.payment_id
        FROM funding WHERE subscription.id = funding.id
        """
    )

    for table, column, _target, _ondelete in DETACHED_REFERENCES:
        op.drop_constraint(f"{table}_{column}_fkey", table, type_="foreignkey")
    op.drop_constraint("payments_plan_id_fkey", "payments", type_="foreignkey")
    op.create_foreign_key(
        "payments_plan_id_fkey", "payments", "billing_plans", ["plan_id"], ["id"], ondelete="RESTRICT"
    )

    op.create_table(
        "payment_receipts",
        sa.Column("payment_provider", sa.String(length=64), nullable=False),
        sa.Column("provider_receipt_id", sa.String(length=255), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=64), nullable=False),
        sa.Column("recognized_minor", sa.BigInteger(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_reference", sa.String(length=500), nullable=True),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("amount_minor >= 0", name="ck_payment_receipts_amount_nonnegative"),
        sa.CheckConstraint(
            "recognized_minor >= 0 AND recognized_minor <= amount_minor",
            name="ck_payment_receipts_recognized_bounded",
        ),
        sa.UniqueConstraint("payment_provider", "provider_receipt_id", name="uq_payment_receipts_provider_id"),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_payment_receipts_payment_id", "payment_receipts", ["payment_id"])

    op.add_column("calls", sa.Column("billing_plan_id", sa.Uuid(), nullable=True))
    op.add_column("calls", sa.Column("billing_cycle_start", sa.DateTime(timezone=True), nullable=True))
    op.add_column("calls", sa.Column("billing_included_seconds", sa.Integer(), nullable=True))
    op.create_index(
        "uq_cost_events_telephony_marking",
        "cost_events",
        ["call_id"],
        unique=True,
        postgresql_where=sa.text("category = 'telephony_marking' AND call_id IS NOT NULL"),
    )

    op.create_table(
        "subscription_usage_cycles",
        sa.Column("subscription_id", sa.Uuid(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("bundle_seconds_used", sa.BigInteger(), nullable=False),
        sa.Column("bundle_adjustment_seconds", sa.BigInteger(), nullable=False),
        sa.Column("debit_minor", sa.BigInteger(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("bundle_seconds_used >= 0", name="ck_subscription_usage_cycles_bundle_nonneg"),
        sa.UniqueConstraint("subscription_id", "starts_at", name="uq_subscription_usage_cycles_start"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_subscription_usage_cycles_subscription_id", "subscription_usage_cycles", ["subscription_id"])
    op.execute(
        """
        INSERT INTO subscription_usage_cycles (
            id, subscription_id, starts_at, bundle_seconds_used, bundle_adjustment_seconds, debit_minor
        )
        SELECT gen_random_uuid(), id, usage_cycle_start, cycle_bundle_seconds_used, 0, cycle_debit_minor
        FROM subscriptions
        """
    )

    op.create_table(
        "partner_commission_allocations",
        sa.Column("customer_workspace_id", sa.Uuid(), nullable=False),
        sa.Column("currency", sa.String(length=64), nullable=False),
        sa.Column("basis_minor", sa.BigInteger(), nullable=False),
        sa.Column("refunded_before_close_minor", sa.BigInteger(), nullable=False),
        sa.Column("rate_percent", sa.Integer(), nullable=False),
        sa.Column("commission_minor", sa.BigInteger(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("statement_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("basis_minor >= 0", name="ck_partner_allocation_basis_nonnegative"),
        sa.CheckConstraint("refunded_before_close_minor >= 0", name="ck_partner_allocation_refunded_nonnegative"),
        sa.CheckConstraint(
            "commission_minor >= 0 AND commission_minor <= basis_minor", name="ck_partner_allocation_commission_bounded"
        ),
        sa.CheckConstraint("rate_percent BETWEEN 0 AND 100", name="ck_partner_allocation_rate_bounded"),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["statement_id"], ["partner_statements.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("payment_id"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_partner_commission_allocations_statement_id", "partner_commission_allocations", ["statement_id"]
    )

    op.create_table(
        "financial_archives",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("subscription_id", sa.Uuid(), nullable=True),
        sa.Column("country_code", sa.String(length=64), nullable=False),
        sa.Column("currency", sa.String(length=64), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retain_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retention_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("wallet_balance_minor", sa.BigInteger(), nullable=False),
        sa.Column("service_paid_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("partner_enrolled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("partner_tier", sa.String(length=64), nullable=True),
        sa.Column("partner_tier_below_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("partner_closed_through", sa.DateTime(timezone=True), nullable=True),
        sa.Column("legal_name", sa.String(length=500), nullable=True),
        sa.Column("tax_id", sa.String(length=20), nullable=True),
        sa.Column("tax_id_kind", sa.String(length=64), nullable=True),
        sa.Column("legal_address", sa.Text(), nullable=True),
        sa.Column("contact_email", sa.String(length=255), nullable=True),
        sa.Column("obligations_resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_reference", sa.String(length=500), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("wallet_balance_minor >= 0", name="ck_financial_archive_wallet_nonnegative"),
        sa.UniqueConstraint("workspace_id"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_financial_archives_retain_until", "financial_archives", ["retain_until"])


def downgrade() -> None:
    op.execute(
        """
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM financial_archives)
                OR EXISTS (SELECT 1 FROM partner_commission_allocations)
                OR EXISTS (SELECT 1 FROM payment_receipts)
                OR EXISTS (SELECT 1 FROM payments) THEN
                RAISE EXCEPTION 'Financial history exists; reconcile and preserve it before downgrading';
            END IF;
        END $$
        """
    )
    op.drop_column("phone_numbers", "rental_anchor_day")
    op.drop_column("phone_numbers", "rental_reservation_id")
    op.drop_column("workspaces", "partner_closed_through")
    for table, column, target, ondelete in DETACHED_REFERENCES:
        op.create_foreign_key(f"{table}_{column}_fkey", table, target, [column], ["id"], ondelete=ondelete)
    op.drop_constraint("payments_plan_id_fkey", "payments", type_="foreignkey")
    op.create_foreign_key(
        "payments_plan_id_fkey", "payments", "billing_plans", ["plan_id"], ["id"], ondelete="SET NULL"
    )

    op.drop_table("financial_archives")
    op.drop_table("partner_commission_allocations")
    op.drop_table("subscription_usage_cycles")
    op.drop_table("payment_receipts")
    op.execute("DROP SEQUENCE payment_order_reference_seq")
    op.drop_index("uq_cost_events_telephony_marking", table_name="cost_events")
    op.drop_column("calls", "billing_included_seconds")
    op.drop_column("calls", "billing_cycle_start")
    op.drop_column("calls", "billing_plan_id")
    op.drop_index("ix_payments_partner_workspace_id", table_name="payments")
    op.drop_column("payments", "partner_workspace_id")
    op.drop_column("payments", "service_period_end")
    op.drop_column("payments", "service_period_start")
    op.drop_column("payments", "reconciliation_required")
    op.drop_column("payments", "wallet_credit_minor")
    op.drop_column("payments", "received_amount")
    op.drop_column("subscriptions", "access_suspended_at")
    op.drop_column("subscriptions", "funding_payment_id")
    op.drop_column("subscriptions", "usage_anchor_day")
    for table, column in reversed(WIDENED_MONEY_COLUMNS):
        op.alter_column(table, column, existing_type=sa.BigInteger(), type_=sa.Integer())
