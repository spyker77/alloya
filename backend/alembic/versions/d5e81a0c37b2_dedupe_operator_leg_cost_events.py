"""Dedupe operator leg cost events and give messages a kind

Revision ID: d5e81a0c37b2
Revises: c9d2f7a41e08
Create Date: 2026-08-08

"""

from collections.abc import Sequence

from alembic import op

revision: str = "d5e81a0c37b2"
down_revision: str | Sequence[str] | None = "c9d2f7a41e08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        DELETE FROM cost_events a
        USING cost_events b
        WHERE a.category = 'telephony_transfer'
          AND b.category = 'telephony_transfer'
          AND a.call_id = b.call_id
          AND a.call_id IS NOT NULL
          AND (a.created_at, a.id) > (b.created_at, b.id)
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_cost_events_telephony_transfer
        ON cost_events (call_id)
        WHERE category = 'telephony_transfer' AND call_id IS NOT NULL
    """)

    op.execute("ALTER TABLE messages ADD COLUMN kind VARCHAR(32) NOT NULL DEFAULT 'SPEECH'")
    op.execute("""
        UPDATE messages
        SET kind = CASE
                WHEN speaker = 'SYSTEM' AND content LIKE '[WHISPER] %' THEN 'WHISPER'
                ELSE 'INTERNAL'
            END
        WHERE speaker IN ('SYSTEM', 'TOOL_CALL')
    """)

    op.execute("ALTER TABLE calls ADD COLUMN client_reference VARCHAR(255)")
    op.execute("""
        CREATE UNIQUE INDEX uq_calls_client_reference
        ON calls (workspace_id, client_reference)
        WHERE client_reference IS NOT NULL
    """)

    op.execute("ALTER TABLE api_keys ADD COLUMN role VARCHAR(32) NOT NULL DEFAULT 'MEMBER'")

    op.execute("CREATE INDEX ix_calls_workspace_updated ON calls (workspace_id, updated_at, id)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_calls_workspace_updated")
    op.execute("ALTER TABLE api_keys DROP COLUMN role")
    op.execute("DROP INDEX IF EXISTS uq_calls_client_reference")
    op.execute("ALTER TABLE calls DROP COLUMN client_reference")
    op.execute("ALTER TABLE messages DROP COLUMN kind")
    op.execute("DROP INDEX IF EXISTS uq_cost_events_telephony_transfer")
