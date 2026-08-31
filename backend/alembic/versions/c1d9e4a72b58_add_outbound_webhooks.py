"""Outbound webhooks: endpoints, outbox events and per-endpoint deliveries

Revision ID: c1d9e4a72b58
Revises: f2c9a6b41d73
Create Date: 2026-08-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c1d9e4a72b58"
down_revision: str | Sequence[str] | None = "f2c9a6b41d73"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("campaigns", sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("campaigns", sa.Column("paused_reason", sa.String(length=255), nullable=True))
    op.add_column("subscriptions", sa.Column("status_changed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("subscriptions", sa.Column("status_reason", sa.String(length=255), nullable=True))
    op.add_column("phone_numbers", sa.Column("status_changed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("phone_numbers", sa.Column("status_reason", sa.String(length=255), nullable=True))
    op.add_column("integration_connections", sa.Column("status_changed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("integration_connections", sa.Column("status_reason", sa.String(length=255), nullable=True))

    op.create_table(
        "webhook_endpoints",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=True),
        sa.Column("encrypted_secret", sa.LargeBinary(), nullable=False),
        sa.Column("encryption_key_version", sa.Integer(), nullable=False),
        sa.Column("encrypted_previous_secret", sa.LargeBinary(), nullable=True),
        sa.Column("previous_secret_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("consecutive_failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column("event_types", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "url", name="uq_webhook_endpoints_workspace_url"),
    )
    op.create_index("ix_webhook_endpoints_workspace_id", "webhook_endpoints", ["workspace_id"])
    op.create_index("ix_webhook_endpoints_status", "webhook_endpoints", ["status"])

    op.create_table(
        "webhook_events",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("call_id", sa.UUID(), nullable=True),
        sa.Column("campaign_id", sa.UUID(), nullable=True),
        sa.Column("subscription_id", sa.UUID(), nullable=True),
        sa.Column("phone_number_id", sa.UUID(), nullable=True),
        sa.Column("integration_connection_id", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["call_id"], ["calls.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["campaign_id"], ["campaigns.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["subscription_id"], ["subscriptions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["phone_number_id"], ["phone_numbers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["integration_connection_id"], ["integration_connections.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_webhook_events_workspace_id", "webhook_events", ["workspace_id"])
    op.create_index("ix_webhook_events_call_id", "webhook_events", ["call_id"])
    op.create_index("ix_webhook_events_campaign_id", "webhook_events", ["campaign_id"])
    op.create_index("ix_webhook_events_subscription_id", "webhook_events", ["subscription_id"])
    op.create_index("ix_webhook_events_phone_number_id", "webhook_events", ["phone_number_id"])
    op.create_index("ix_webhook_events_integration_connection_id", "webhook_events", ["integration_connection_id"])
    op.execute(
        "CREATE UNIQUE INDEX ix_webhook_events_call_type_unique ON webhook_events "
        "(call_id, event_type) WHERE call_id IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX ix_webhook_events_campaign_type_occurred_unique ON webhook_events "
        "(campaign_id, event_type, occurred_at) WHERE campaign_id IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX ix_webhook_events_subscription_type_occurred_unique ON webhook_events "
        "(subscription_id, event_type, occurred_at) WHERE subscription_id IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX ix_webhook_events_phone_number_type_occurred_unique ON webhook_events "
        "(phone_number_id, event_type, occurred_at) WHERE phone_number_id IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX ix_webhook_events_integration_type_occurred_unique ON webhook_events "
        "(integration_connection_id, event_type, occurred_at) WHERE integration_connection_id IS NOT NULL"
    )

    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("event_id", sa.UUID(), nullable=False),
        sa.Column("endpoint_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["event_id"], ["webhook_events.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["endpoint_id"], ["webhook_endpoints.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id", "endpoint_id", name="uq_webhook_deliveries_event_endpoint"),
    )
    op.create_index("ix_webhook_deliveries_workspace_id", "webhook_deliveries", ["workspace_id"])
    op.create_index("ix_webhook_deliveries_event_id", "webhook_deliveries", ["event_id"])
    op.create_index("ix_webhook_deliveries_endpoint_id", "webhook_deliveries", ["endpoint_id"])
    op.create_index("ix_webhook_deliveries_due", "webhook_deliveries", ["status", "next_attempt_at"])


def downgrade() -> None:
    op.drop_table("webhook_deliveries")
    op.drop_table("webhook_events")
    op.drop_table("webhook_endpoints")
    op.drop_column("integration_connections", "status_reason")
    op.drop_column("integration_connections", "status_changed_at")
    op.drop_column("phone_numbers", "status_reason")
    op.drop_column("phone_numbers", "status_changed_at")
    op.drop_column("subscriptions", "status_reason")
    op.drop_column("subscriptions", "status_changed_at")
    op.drop_column("campaigns", "paused_reason")
    op.drop_column("campaigns", "paused_at")
