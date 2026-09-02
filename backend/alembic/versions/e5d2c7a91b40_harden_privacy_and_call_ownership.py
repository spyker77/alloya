"""Harden privacy evidence and call ownership

Revision ID: e5d2c7a91b40
Revises: c1d9e4a72b58
Create Date: 2026-09-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e5d2c7a91b40"
down_revision: str | Sequence[str] | None = "c1d9e4a72b58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("call_sessions", "phone_number_id", existing_type=postgresql.UUID(as_uuid=True), nullable=True)
    # Only one live lifecycle row may own a call. Preserve history; if old data contains duplicate
    # live rows, retain the newest and close the rest before installing the partial unique index.
    op.execute(
        """
        WITH ranked AS (
          SELECT id, row_number() OVER (PARTITION BY call_id ORDER BY created_at DESC, id DESC) AS rn
          FROM call_sessions
          WHERE status IN ('CONNECTING', 'ACTIVE')
        )
        UPDATE call_sessions
        SET status = 'STALE', ended_at = now(), disconnect_reason = 'HEARTBEAT_TIMEOUT'
        WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
        """
    )
    op.create_index(
        "uq_call_sessions_active_call",
        "call_sessions",
        ["call_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('CONNECTING', 'ACTIVE')"),
    )

    # A legal evidence journal must not cascade with editable product state and a fresh attestation
    # must append, not overwrite the statement that covered already-placed calls.
    op.drop_constraint("uq_attestation_campaign_version", "campaign_attestations", type_="unique")
    op.drop_constraint("campaign_attestations_campaign_id_fkey", "campaign_attestations", type_="foreignkey")
    op.drop_constraint("campaign_attestations_workspace_id_fkey", "campaign_attestations", type_="foreignkey")
    op.drop_constraint("campaign_attestations_attested_by_id_fkey", "campaign_attestations", type_="foreignkey")
    op.add_column(
        "campaign_attestations",
        sa.Column(
            "reason",
            sa.Enum(
                "USER_ATTESTED",
                "SUBJECT_ERASURE",
                name="campaignattestationreasonenum",
                native_enum=False,
                length=32,
            ),
            nullable=False,
            server_default="USER_ATTESTED",
        ),
    )
    op.add_column(
        "campaign_attestations",
        sa.Column("derived_from_id", postgresql.UUID(as_uuid=True), nullable=True),
    )

    op.create_table(
        "compliance_audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "action",
            sa.Enum(
                "EXPORT",
                "ERASE",
                name="complianceauditactionenum",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("requested_by_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("subject_digest", sa.String(length=64), nullable=False),
        sa.Column("subject_last4", sa.String(length=4), nullable=False),
        sa.Column("result_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("request_ip", postgresql.INET(), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_compliance_audit_events_action", "compliance_audit_events", ["action"])
    op.create_index("ix_compliance_audit_events_workspace_id", "compliance_audit_events", ["workspace_id"])
    op.create_index("ix_compliance_audit_events_requested_by_id", "compliance_audit_events", ["requested_by_id"])

    op.execute(
        """
        CREATE FUNCTION reject_append_only_mutation() RETURNS trigger AS $$
        BEGIN
          RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in ("campaign_attestations", "compliance_audit_events"):
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_append_only_mutation()"
        )


def downgrade() -> None:
    for table in ("campaign_attestations", "compliance_audit_events"):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
    op.execute("DROP FUNCTION IF EXISTS reject_append_only_mutation()")

    op.drop_index("ix_compliance_audit_events_requested_by_id", table_name="compliance_audit_events")
    op.drop_index("ix_compliance_audit_events_workspace_id", table_name="compliance_audit_events")
    op.drop_index("ix_compliance_audit_events_action", table_name="compliance_audit_events")
    op.drop_table("compliance_audit_events")

    # Collapse the append-only journal only for a legacy downgrade that requires one row/version.
    op.execute(
        """
        DELETE FROM campaign_attestations a
        USING campaign_attestations newer
        WHERE a.campaign_id = newer.campaign_id
          AND a.text_version = newer.text_version
          AND (a.attested_at, a.id) < (newer.attested_at, newer.id)
        """
    )
    op.execute("DELETE FROM campaign_attestations WHERE campaign_id NOT IN (SELECT id FROM campaigns)")
    op.execute("DELETE FROM campaign_attestations WHERE workspace_id NOT IN (SELECT id FROM workspaces)")
    op.execute(
        "UPDATE campaign_attestations SET attested_by_id = NULL WHERE attested_by_id NOT IN (SELECT id FROM users)"
    )
    op.create_foreign_key(
        "campaign_attestations_campaign_id_fkey",
        "campaign_attestations",
        "campaigns",
        ["campaign_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "campaign_attestations_workspace_id_fkey",
        "campaign_attestations",
        "workspaces",
        ["workspace_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "campaign_attestations_attested_by_id_fkey",
        "campaign_attestations",
        "users",
        ["attested_by_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint(
        "uq_attestation_campaign_version",
        "campaign_attestations",
        ["campaign_id", "text_version"],
    )
    op.drop_column("campaign_attestations", "derived_from_id")
    op.drop_column("campaign_attestations", "reason")

    op.drop_index("uq_call_sessions_active_call", table_name="call_sessions")
    op.execute("DELETE FROM call_sessions WHERE phone_number_id IS NULL")
    op.alter_column("call_sessions", "phone_number_id", existing_type=postgresql.UUID(as_uuid=True), nullable=False)
