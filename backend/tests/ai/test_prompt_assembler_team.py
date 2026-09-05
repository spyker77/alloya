from datetime import datetime, timedelta, timezone

from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt

MEMBERS = [
    {"name": "Архитектор", "description": "проектирование и планировки"},
    {"name": "Дизайнер", "description": "подбор материалов и стиль"},
]
NOW = datetime(2026, 6, 2, 14, 30, tzinfo=timezone(timedelta(hours=3)))


def _assemble(team_members, mode=PromptModeEnum.VOICE):
    return assemble_system_prompt(
        user_prompt="",
        has_knowledge_base=False,
        can_transfer_to_human=True,
        can_schedule_callback=True,
        mode=mode,
        voice="marina",
        team_members=team_members,
        now=NOW,
    )


def test_team_section_present_with_members():
    result = _assemble(MEMBERS)
    assert "## Команда" in result
    assert "Архитектор" in result and "проектирование и планировки" in result
    assert "Дизайнер" in result


def test_team_member_prompt_omits_control_flow_tools():
    result = _assemble(MEMBERS)
    assert "transfer_to_assistant" not in result
    assert "end_call" not in result
    assert "transfer_to_human" not in result
    assert "не кладите трубку" in result


def test_team_section_absent_without_members():
    assert "## Команда" not in _assemble([])
    assert "## Команда" not in _assemble(None)


def test_team_section_present_in_text_mode():
    assert "## Команда" in _assemble(MEMBERS, mode=PromptModeEnum.TEXT)


def test_team_member_without_description_lists_name_only():
    result = _assemble([{"name": "Оператор", "description": None}])
    assert "**Оператор**" in result
    assert "Оператор —" not in result  # no dangling separator when description is empty


def test_team_member_blank_name_skipped():
    result = _assemble([{"name": "  ", "description": "x"}, {"name": "Реал", "description": "y"}])
    team_block = result[result.index("## Команда") :]
    assert "Реал" in team_block
    assert team_block.count("- **") == 1
