"""Guideline excerpts live only as turns

Revision ID: d4f2a71c8e93
Revises: b9e1d4c72a35
Create Date: 2026-09-05 20:10:00.000000

"""

import json
import re
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4f2a71c8e93"
down_revision: str | Sequence[str] | None = "b9e1d4c72a35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SPEAKER_BY_LABEL = {
    "собеседник": "caller",
    "клиент": "caller",
    "звонящий": "caller",
    "ассистент": "assistant",
    "оператор": "operator",
    "сотрудник": "operator",
}
LABEL_BY_SPEAKER = {"caller": "Собеседник", "assistant": "Ассистент", "operator": "Оператор"}
LABEL_PATTERN = re.compile(rf"^\s*({'|'.join(SPEAKER_BY_LABEL)})\s*:\s*", re.IGNORECASE)


def parse_excerpt(text: str) -> list[dict[str, str]]:
    turns: list[dict[str, str]] = []
    for line in text.splitlines():
        if match := LABEL_PATTERN.match(line):
            turns.append({"speaker": SPEAKER_BY_LABEL[match.group(1).lower()], "text": line[match.end() :].strip()})
        elif turns:
            turns[-1]["text"] = f"{turns[-1]['text']}\n{line}".strip()
        elif line.strip():
            turns.append({"speaker": "caller", "text": line.strip()})
    return [turn for turn in turns if turn["text"]]


def render_excerpt(turns: list[dict[str, str]]) -> str:
    return "\n".join(f"{LABEL_BY_SPEAKER[turn['speaker']]}: {turn['text']}" for turn in turns)


def upgrade() -> None:
    connection = op.get_bind()
    rows = connection.execute(
        sa.text("SELECT id, transcript_excerpt FROM assistant_guidelines WHERE excerpt_turns IS NULL")
    ).all()
    for row_id, excerpt in rows:
        connection.execute(
            sa.text("UPDATE assistant_guidelines SET excerpt_turns = CAST(:turns AS jsonb) WHERE id = :id"),
            {"turns": json.dumps(parse_excerpt(excerpt or ""), ensure_ascii=False), "id": row_id},
        )
    op.alter_column("assistant_guidelines", "excerpt_turns", nullable=False)
    op.drop_column("assistant_guidelines", "transcript_excerpt")


def downgrade() -> None:
    op.add_column(
        "assistant_guidelines",
        sa.Column("transcript_excerpt", sa.Text(), nullable=False, server_default=""),
    )
    connection = op.get_bind()
    for row_id, turns in connection.execute(sa.text("SELECT id, excerpt_turns FROM assistant_guidelines")).all():
        connection.execute(
            sa.text("UPDATE assistant_guidelines SET transcript_excerpt = :text WHERE id = :id"),
            {"text": render_excerpt(turns or []), "id": row_id},
        )
    op.alter_column("assistant_guidelines", "excerpt_turns", nullable=True)
