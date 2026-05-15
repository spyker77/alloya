"""Refactor billing and payment

Bundles three schema reshapes + one tracking-column removal:

1. ``cost_events.amount`` (Float, major-units) → ``amount_minor`` (BigInteger, kopecks)
   — aligns the COGS ledger with the rest of the codebase, which is pure-int kopecks.
2. ``legal_entity_profiles``: replace RU-specific ``inn`` with polymorphic
   ``tax_id`` + ``tax_id_kind``, and namespace ``legal_form`` enum values per
   region (``LLC`` → ``RU_LLC`` etc) so non-RU rows can be added by extending
   the enum, not the columns.
3. ``legal_entity_profiles.invoiced_via``: new nullable column for per-rail
   debounce of invoice issuance.
4. ``payments.refunded_at``: dropped — refund handling is fully manual and
   no longer tracked in the data model.

The first three carry **data backfills** that autogenerate cannot produce.
NOT NULL columns are added as nullable, populated by ``op.execute``, then
tightened — the only sequence that works on a populated table.

Revision ID: ca0c83910da4
Revises: e222db777d32
Create Date: 2026-05-15 10:38:28.083482

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "ca0c83910da4"
down_revision: str | None = "e222db777d32"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- cost_events: amount (Float, major) → amount_minor (BigInteger, kopecks) ---
    op.add_column("cost_events", sa.Column("amount_minor", sa.BigInteger(), nullable=True))
    op.execute("UPDATE cost_events SET amount_minor = ROUND(amount * 100)::BIGINT WHERE amount IS NOT NULL")
    op.alter_column("cost_events", "amount_minor", nullable=False)
    op.drop_column("cost_events", "amount")

    # --- legal_entity_profiles: polymorphic tax_id ---
    op.add_column(
        "legal_entity_profiles",
        sa.Column("tax_id", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "legal_entity_profiles",
        sa.Column(
            "tax_id_kind",
            sa.Enum(
                "INN_RU_ORG",
                "INN_RU_IP",
                "UNP_BY",
                "BIN_KZ",
                "IIN_KZ",
                name="taxidkindenum",
                native_enum=False,
                length=64,
            ),
            nullable=True,
        ),
    )
    op.execute(
        """
        UPDATE legal_entity_profiles
        SET tax_id = inn,
            tax_id_kind = CASE
                WHEN length(inn) = 10 THEN 'INN_RU_ORG'
                WHEN length(inn) = 12 THEN 'INN_RU_IP'
                ELSE 'INN_RU_ORG'
            END
        WHERE inn IS NOT NULL
        """
    )
    op.alter_column("legal_entity_profiles", "tax_id", nullable=False)
    op.alter_column("legal_entity_profiles", "tax_id_kind", nullable=False)

    # --- legal_entity_profiles.legal_form: namespace per region (LLC → RU_LLC etc) ---
    # Plain varchar storing the enum *name*; pure data remap, no DDL.
    op.execute(
        """
        UPDATE legal_entity_profiles
        SET legal_form = 'RU_' || legal_form
        WHERE legal_form IN ('LLC', 'IP', 'JSC', 'NONPROFIT')
        """
    )

    # --- legal_entity_profiles.invoiced_via: nullable, no backfill needed ---
    op.add_column(
        "legal_entity_profiles",
        sa.Column(
            "invoiced_via",
            sa.Enum(
                "CLOUDPAYMENTS",
                "BEPAID",
                "BANK_TRANSFER",
                "TBANK_BUSINESS",
                "TOCHKA_BUSINESS",
                name="paymentproviderenum",
                native_enum=False,
                length=64,
            ),
            nullable=True,
        ),
    )

    # --- legal_entity_profiles: swap index, drop inn ---
    op.drop_index(op.f("ix_legal_entity_profiles_inn"), table_name="legal_entity_profiles")
    op.create_index(op.f("ix_legal_entity_profiles_tax_id"), "legal_entity_profiles", ["tax_id"], unique=False)
    op.drop_column("legal_entity_profiles", "inn")

    # --- payments.refunded_at: removed (refund tracking deleted from the data model) ---
    op.drop_column("payments", "refunded_at")


def downgrade() -> None:
    # --- payments.refunded_at: restore (nullable — no history to backfill) ---
    op.add_column(
        "payments", sa.Column("refunded_at", postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True)
    )

    # --- legal_entity_profiles: re-add inn, backfill from tax_id (RU rows only) ---
    op.add_column(
        "legal_entity_profiles",
        sa.Column("inn", sa.VARCHAR(length=12), autoincrement=False, nullable=True),
    )
    op.execute(
        """
        UPDATE legal_entity_profiles
        SET inn = tax_id
        WHERE tax_id_kind IN ('INN_RU_ORG', 'INN_RU_IP')
        """
    )
    # Refuse to downgrade if any non-RU tax IDs exist — they'd be silently lost.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM legal_entity_profiles WHERE tax_id_kind NOT IN ('INN_RU_ORG', 'INN_RU_IP')) THEN
                RAISE EXCEPTION 'Non-RU tax IDs present; cannot downgrade without data loss';
            END IF;
        END $$;
        """
    )
    op.alter_column("legal_entity_profiles", "inn", nullable=False)
    op.drop_index(op.f("ix_legal_entity_profiles_tax_id"), table_name="legal_entity_profiles")
    op.create_index(op.f("ix_legal_entity_profiles_inn"), "legal_entity_profiles", ["inn"], unique=False)

    # --- legal_form: reverse the region namespacing ---
    op.execute(
        """
        UPDATE legal_entity_profiles
        SET legal_form = substring(legal_form FROM 4)
        WHERE legal_form IN ('RU_LLC', 'RU_IP', 'RU_JSC', 'RU_NONPROFIT')
        """
    )

    op.drop_column("legal_entity_profiles", "invoiced_via")
    op.drop_column("legal_entity_profiles", "tax_id_kind")
    op.drop_column("legal_entity_profiles", "tax_id")

    # --- cost_events.amount_minor → amount (Float, major-units) ---
    op.add_column(
        "cost_events", sa.Column("amount", sa.DOUBLE_PRECISION(precision=53), autoincrement=False, nullable=True)
    )
    op.execute("UPDATE cost_events SET amount = amount_minor / 100.0 WHERE amount_minor IS NOT NULL")
    op.alter_column("cost_events", "amount", nullable=False)
    op.drop_column("cost_events", "amount_minor")
