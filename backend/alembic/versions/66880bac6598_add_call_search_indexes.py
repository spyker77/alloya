"""Create call search indexes (FTS vectors + trigram)

Revision ID: 66880bac6598
Revises: cc60ae04f701
Create Date: 2026-06-11 16:29:31.180610

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "66880bac6598"
down_revision: str | None = "cc60ae04f701"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Explicit 'russian' regconfig keeps to_tsvector immutable (GENERATED columns require it). replace()
# folds the optional letter ё→е before stemming so «приём»/«прием» share a lexeme; the query side
# folds the same way (see CallService._fold_yo). calls = topic/outcome text; messages = transcript turns.
_CALLS_EXPR = (
    "to_tsvector('russian', "
    "replace(replace(coalesce(summary, '') || ' ' || coalesce(outcome_summary, ''), 'ё', 'е'), 'Ё', 'Е'))"
)
_MESSAGES_EXPR = "to_tsvector('russian', replace(replace(content, 'ё', 'е'), 'Ё', 'Е'))"


def upgrade() -> None:
    op.execute(f"ALTER TABLE calls ADD COLUMN search_vector tsvector GENERATED ALWAYS AS ({_CALLS_EXPR}) STORED")
    op.execute("CREATE INDEX ix_calls_search_vector ON calls USING gin (search_vector)")
    op.execute(f"ALTER TABLE messages ADD COLUMN search_vector tsvector GENERATED ALWAYS AS ({_MESSAGES_EXPR}) STORED")
    op.execute("CREATE INDEX ix_messages_search_vector ON messages USING gin (search_vector)")

    # Trigram indexes make the substring phone + assistant-name branches index-driven instead of a
    # per-workspace seq scan (the 84ms phone branch measured at 200k calls).
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute("CREATE INDEX ix_calls_called_number_trgm ON calls USING gin (called_number gin_trgm_ops)")
    op.execute("CREATE INDEX ix_calls_outgoing_number_trgm ON calls USING gin (outgoing_number gin_trgm_ops)")
    op.execute(
        "CREATE INDEX ix_calls_assistant_name_trgm ON calls USING gin ((assistant_config ->> 'name') gin_trgm_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_calls_assistant_name_trgm")
    op.execute("DROP INDEX IF EXISTS ix_calls_outgoing_number_trgm")
    op.execute("DROP INDEX IF EXISTS ix_calls_called_number_trgm")
    # pg_trgm extension left in place — harmless and may be relied on elsewhere.
    op.execute("DROP INDEX IF EXISTS ix_messages_search_vector")
    op.execute("ALTER TABLE messages DROP COLUMN IF EXISTS search_vector")
    op.execute("DROP INDEX IF EXISTS ix_calls_search_vector")
    op.execute("ALTER TABLE calls DROP COLUMN IF EXISTS search_vector")
