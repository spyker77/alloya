"""Backfill workspace_created journal events

Revision ID: b7e3d9c41a52
Revises: a6e4c2b91d70
Create Date: 2026-09-03 13:20:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "b7e3d9c41a52"
down_revision: str | Sequence[str] | None = "a6e4c2b91d70"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO workspace_membership_events
            (id, event_type, workspace_id, subject_user_id, actor_user_id, role, occurred_at, created_at, updated_at)
        SELECT gen_random_uuid(), 'WORKSPACE_CREATED', w.id, m.user_id, m.user_id, 'OWNER', w.created_at, now(), now()
        FROM workspaces w
        JOIN LATERAL (
            SELECT user_id
            FROM workspace_memberships
            WHERE workspace_id = w.id AND role = 'OWNER'
            ORDER BY joined_at ASC
            LIMIT 1
        ) m ON true
        WHERE NOT EXISTS (
            SELECT 1 FROM workspace_membership_events e
            WHERE e.workspace_id = w.id AND e.event_type = 'WORKSPACE_CREATED'
        )
        """
    )


def downgrade() -> None:
    pass
