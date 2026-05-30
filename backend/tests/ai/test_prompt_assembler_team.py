from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt

_MEMBERS = [
    {"name": "Архитектор", "description": "проектирование и планировки"},
    {"name": "Дизайнер", "description": "подбор материалов и стиль"},
]


def _assemble(team_members, mode=PromptModeEnum.VOICE):
    return assemble_system_prompt(
        user_prompt="",
        enabled_builtin_tools=[],
        has_knowledge_base=False,
        custom_tools=None,
        mode=mode,
        voice="marina",
        team_members=team_members,
    )


def test_team_section_present_with_members():
    result = _assemble(_MEMBERS)
    assert "## Команда" in result
    assert "`transfer_to_assistant`" in result
    assert "Архитектор" in result and "проектирование и планировки" in result
    assert "Дизайнер" in result


def test_team_transfer_graceful_fallbacks():
    result = _assemble(_MEMBERS).lower()
    assert "оператор" in result
    assert "обратный звонок" in result
    assert "не здоровайся заново" not in result


def test_team_section_absent_without_members():
    assert "## Команда" not in _assemble([])
    assert "## Команда" not in _assemble(None)


def test_team_section_present_in_text_mode():
    assert "## Команда" in _assemble(_MEMBERS, mode=PromptModeEnum.TEXT)


def test_team_member_without_description_lists_name_only():
    result = _assemble([{"name": "Оператор", "description": None}])
    assert "**Оператор**" in result
    assert "Оператор —" not in result  # no dangling separator when description is empty


def test_team_member_blank_name_skipped():
    result = _assemble([{"name": "  ", "description": "x"}, {"name": "Реал", "description": "y"}])
    team_block = result[result.index("## Команда") :]
    assert "Реал" in team_block
    assert team_block.count("- **") == 1
