"""Use LiveTTS voices for active assistants and pending calls

Revision ID: a6b3d8f91e20
Revises: d41c7e9b2a58
Create Date: 2026-09-27

"""

from alembic import op

revision = "a6b3d8f91e20"
down_revision = "d41c7e9b2a58"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TEMP TABLE livetts_voice_migration ON COMMIT DROP AS
        SELECT voice AS old_voice, amplua AS old_amplua,
            CASE voice
                WHEN 'marina' THEN 'sofia' WHEN 'lera' THEN 'sofia'
                WHEN 'dasha' THEN 'vera' WHEN 'jane' THEN 'vera'
                WHEN 'alena' THEN 'irina' WHEN 'julia' THEN 'irina'
                WHEN 'masha' THEN 'irina' WHEN 'omazh' THEN 'irina'
                WHEN 'ermil' THEN 'vasily' WHEN 'anton' THEN 'sergey'
                WHEN 'zahar' THEN 'denis' WHEN 'alexander' THEN 'denis'
                WHEN 'kirill' THEN 'denis'
                ELSE voice
            END AS new_voice,
            CASE
                WHEN voice IN ('marina', 'lera', 'dasha', 'jane') THEN 'CASUAL'
                WHEN voice IN ('ermil', 'anton') THEN
                    CASE WHEN amplua = 'GOOD' THEN 'SALES' ELSE 'SUPPORT' END
                WHEN amplua IN ('STRICT', 'EVIL') THEN 'FORMAL'
                WHEN amplua = 'GOOD' THEN 'SALES'
                WHEN amplua IN ('FRIENDLY', 'WHISPER') THEN 'SUPPORT'
                ELSE amplua
            END AS new_amplua
        FROM (
            SELECT voice, amplua FROM assistants
            UNION
            SELECT assistant_config->>'voice', upper(coalesce(assistant_config->>'amplua', 'neutral'))
            FROM calls
            WHERE status IN ('SCHEDULED', 'QUEUED', 'PROCESSING') AND assistant_config IS NOT NULL
        ) AS current_voices
        WHERE voice IN ('marina', 'lera', 'dasha', 'jane', 'alena', 'julia', 'masha', 'omazh',
                        'ermil', 'anton', 'zahar', 'alexander', 'kirill')
           OR amplua IN ('GOOD', 'FRIENDLY', 'STRICT', 'EVIL', 'WHISPER')
    """)
    op.execute("""
        UPDATE assistants AS a
        SET voice = m.new_voice, amplua = m.new_amplua, updated_at = now()
        FROM livetts_voice_migration AS m
        WHERE a.voice = m.old_voice AND a.amplua = m.old_amplua
    """)
    op.execute("""
        UPDATE calls AS c
        SET assistant_config = c.assistant_config ||
            jsonb_build_object('voice', m.new_voice, 'amplua', lower(m.new_amplua))
        FROM livetts_voice_migration AS m
        WHERE c.status IN ('SCHEDULED', 'QUEUED', 'PROCESSING')
            AND c.assistant_config->>'voice' = m.old_voice
            AND upper(coalesce(c.assistant_config->>'amplua', 'neutral')) = m.old_amplua
    """)


def downgrade() -> None:
    raise RuntimeError("Voice migration is irreversible; restore the pre-migration voice configuration before rollback")
