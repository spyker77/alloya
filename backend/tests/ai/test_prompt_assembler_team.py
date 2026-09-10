from datetime import datetime, timedelta, timezone

import pytest

from src.ai.prompt_assembler import (
    HANDOFF_ANNOUNCE_PATTERN,
    HANDOFF_RECHECK_PATTERN,
    PromptModeEnum,
    assemble_system_prompt,
)

MEMBERS = [
    {"name": "Архитектор", "description": "проектирование и планировки"},
    {"name": "Дизайнер", "description": "подбор материалов и стиль"},
]
NOW = datetime(2026, 6, 2, 14, 30, tzinfo=timezone(timedelta(hours=3)))


@pytest.mark.parametrize(
    "text",
    [
        "Передам сообщение менеджеру",
        "Передам ваш вопрос команде",
        "Не переведу вас к другому специалисту",
        "Проверю статус банковского перевода",
        "Уточню у коллег сумму перевода",
        "Проверю возможность оплаты переводом",
        "Не буду проверять возможность перевода",
        "Не проверю возможность перевода",
        "Проверю возможность перевода средств",
        "Проверю возможность перевода денег",
    ],
)
def test_a_message_or_a_refused_transfer_is_not_a_handoff_promise(text):
    assert not HANDOFF_ANNOUNCE_PATTERN.search(text)
    assert not HANDOFF_RECHECK_PATTERN.search(text)


@pytest.mark.parametrize(
    "text,target",
    [
        ("Секунду, соединю вас с Ириной", "Ириной"),
        ("Передаю вас в продажи", "продажи"),
        ("С вами продолжит Мария", "Мария"),
    ],
)
def test_a_handoff_promise_is_detected_before_the_target_is_spoken(text, target):
    match = HANDOFF_ANNOUNCE_PATTERN.search(text)
    assert match is not None and match.end() <= text.index(target)


@pytest.mark.parametrize(
    "text",
    ["Сейчас проверю возможность перевода", "Уточню у коллег, можно ли вас соединить"],
)
def test_checking_a_transfer_is_also_a_handoff_promise(text):
    assert HANDOFF_RECHECK_PATTERN.search(text)


def test_an_ambiguous_transfer_check_waits_for_the_completed_response():
    assert not HANDOFF_ANNOUNCE_PATTERN.search("Сейчас проверю возможность перевода")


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
    assert "Ирин" not in result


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
