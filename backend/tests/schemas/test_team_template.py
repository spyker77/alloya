from src.ai.models import DEFAULT_REALTIME_MODEL
from src.enums.assistant import VOICE_AMPLUA_COMPATIBILITY, YandexVoiceEnum
from src.schemas.assistant import AssistantCreate
from src.schemas.role_config import ROLE_CONFIGS
from src.schemas.team_template import TEAM_TEMPLATES


def test_template_ids_match_keys_and_are_unique():
    assert all(tid == t.id for tid, t in TEAM_TEMPLATES.items())
    names = [t.name for t in TEAM_TEMPLATES.values()]
    assert len(names) == len(set(names))


def test_templates_form_a_clean_grid():
    # UX target: a 3-wide gallery — keep the catalog a multiple of 3.
    assert len(TEAM_TEMPLATES) in (6, 9)


def test_every_template_has_multiple_routable_members():
    for t in TEAM_TEMPLATES.values():
        assert len(t.members) >= 2, t.id  # a one-member team can't transfer
        names = [m.name for m in t.members]
        descs = [m.description for m in t.members]
        assert len(names) == len(set(names)), t.id  # distinct names → unambiguous routing
        assert all(d.strip() for d in descs), t.id


def test_member_voice_amplua_pairs_are_compatible():
    for t in TEAM_TEMPLATES.values():
        for m in t.members:
            assert isinstance(m.voice, YandexVoiceEnum)
            assert m.amplua in VOICE_AMPLUA_COMPATIBILITY[m.voice], f"{t.id}/{m.name}"


def test_every_member_builds_a_valid_assistant_create():
    for t in TEAM_TEMPLATES.values():
        for m in t.members:
            rc = ROLE_CONFIGS[m.role]
            AssistantCreate(
                name=m.name,
                description=m.description,
                system_prompt=rc.default_prompt,
                language=rc.default_language,
                voice=m.voice,
                amplua=m.amplua,
                llm_model=DEFAULT_REALTIME_MODEL,
                vad_mode=rc.default_vad_mode,
                silence_timeout_seconds=rc.default_silence_timeout_seconds,
                max_duration_seconds=rc.default_max_duration_seconds,
                first_message=rc.default_first_message,
                first_message_mode=rc.default_first_message_mode,
                enabled_builtin_tools=list(rc.default_enabled_builtin_tools),
                recording_enabled=False,
                role_type=m.role,
            )
