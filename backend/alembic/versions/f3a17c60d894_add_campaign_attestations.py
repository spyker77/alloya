"""Add campaign attestations — consent ownership record for outbound campaigns

Revision ID: f3a17c60d894
Revises: e7b2c94af013
Create Date: 2026-08-14

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f3a17c60d894"
down_revision: str | Sequence[str] | None = "e7b2c94af013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "campaign_attestations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("campaign_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attested_by_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("text_version", sa.String(length=32), nullable=False),
        sa.Column("call_purpose", sa.String(length=32), nullable=False),
        sa.Column("contact_count", sa.Integer(), nullable=False),
        sa.Column("contact_digest", sa.String(length=64), nullable=False),
        sa.Column("attested_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("attested_ip", postgresql.INET(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["campaign_id"], ["campaigns.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["attested_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("campaign_id", "text_version", name="uq_attestation_campaign_version"),
    )
    op.create_index("ix_campaign_attestations_campaign_id", "campaign_attestations", ["campaign_id"])
    op.create_index("ix_campaign_attestations_workspace_id", "campaign_attestations", ["workspace_id"])


def downgrade() -> None:
    op.drop_index("ix_campaign_attestations_workspace_id", table_name="campaign_attestations")
    op.drop_index("ix_campaign_attestations_campaign_id", table_name="campaign_attestations")
    op.drop_table("campaign_attestations")
