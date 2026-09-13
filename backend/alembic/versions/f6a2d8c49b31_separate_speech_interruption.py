import sqlalchemy as sa

from alembic import op

revision = "f6a2d8c49b31"
down_revision = "c8f2a6d91b40"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("interrupted", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute(
        "UPDATE messages SET content = '', interrupted = true WHERE speaker = 'ASSISTANT' AND kind = 'SPEECH' AND content = '…'"
    )


def downgrade() -> None:
    op.execute("UPDATE messages SET content = content || '…' WHERE interrupted AND right(content, 1) <> '…'")
    op.drop_column("messages", "interrupted")
