"""Add append-only workspace membership journal

Revision ID: a6e4c2b91d70
Revises: f7a1c8d42e90
Create Date: 2026-09-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a6e4c2b91d70"
down_revision: str | None = "f7a1c8d42e90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "workspace_membership_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("subject_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("invite_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("previous_role", sa.String(length=64), nullable=True),
        sa.Column("role", sa.String(length=64), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_workspace_membership_events_event_type", "workspace_membership_events", ["event_type"])
    op.create_index("ix_workspace_membership_events_workspace_id", "workspace_membership_events", ["workspace_id"])
    op.create_index(
        "ix_workspace_membership_events_subject_user_id", "workspace_membership_events", ["subject_user_id"]
    )
    op.create_index("ix_workspace_membership_events_actor_user_id", "workspace_membership_events", ["actor_user_id"])
    op.execute(
        "CREATE TRIGGER workspace_membership_events_append_only "
        "BEFORE UPDATE OR DELETE ON workspace_membership_events "
        "FOR EACH ROW EXECUTE FUNCTION reject_append_only_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS workspace_membership_events_append_only ON workspace_membership_events")
    op.drop_index("ix_workspace_membership_events_actor_user_id", table_name="workspace_membership_events")
    op.drop_index("ix_workspace_membership_events_subject_user_id", table_name="workspace_membership_events")
    op.drop_index("ix_workspace_membership_events_workspace_id", table_name="workspace_membership_events")
    op.drop_index("ix_workspace_membership_events_event_type", table_name="workspace_membership_events")
    op.drop_table("workspace_membership_events")
