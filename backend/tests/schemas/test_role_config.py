import re

import pytest

from src.enums.assistant import (
    VOICE_AMPLUA_COMPATIBILITY,
    AgentRoleEnum,
    BuiltinToolEnum,
    FirstMessageModeEnum,
    YandexVoiceEnum,
)
from src.schemas.role_config import BUSINESS_CONTEXT_RULES, ROLE_CONFIGS

CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_has_config(role):
    assert role in ROLE_CONFIGS


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_has_non_empty_prompt(role):
    cfg = ROLE_CONFIGS[role]
    assert cfg.default_prompt
    assert len(cfg.default_prompt) > 100


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_prompt_is_russian(role):
    cfg = ROLE_CONFIGS[role]
    assert CYRILLIC_RE.search(cfg.default_prompt)


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_prompt_has_no_internal_tool_names(role):
    cfg = ROLE_CONFIGS[role]
    leaked = re.compile(r"`[a-z][a-z_]+`").findall(cfg.default_prompt)
    assert not leaked


def test_business_templates_supply_one_shared_boundary_without_a_prose_transfer_destination():
    for role, config in ROLE_CONFIGS.items():
        if role is AgentRoleEnum.CUSTOM:
            continue
        assert config.default_prompt.count(BUSINESS_CONTEXT_RULES) == 1
        assert "Телефон сотрудника для перевода:" not in config.default_prompt
        assert config.default_enabled_builtin_tools == []


def test_role_specific_defaults_do_not_conflate_privacy_opt_out_or_assume_a_booking():
    sales = ROLE_CONFIGS[AgentRoleEnum.SALES_AGENT].default_prompt
    assert "Вопрос о персональных данных — не просьба прекратить звонки" in sales
    assert "от нуля до десяти" in ROLE_CONFIGS[AgentRoleEnum.SATISFACTION_AGENT].default_prompt.lower()
    assert "вашей записи" not in ROLE_CONFIGS[AgentRoleEnum.APPOINTMENT_AGENT].default_first_message
    assert "по вашему счёту" not in ROLE_CONFIGS[AgentRoleEnum.REMINDER_AGENT].default_first_message


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_first_message_matches_mode(role):
    cfg = ROLE_CONFIGS[role]
    if cfg.default_first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST:
        assert cfg.default_first_message
        assert CYRILLIC_RE.search(cfg.default_first_message)


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_tools_are_valid_enum_values(role):
    cfg = ROLE_CONFIGS[role]
    for tool in cfg.default_enabled_builtin_tools:
        assert isinstance(tool, BuiltinToolEnum)


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_default_amplua_compatible_with_default_voice(role):
    cfg = ROLE_CONFIGS[role]
    assert isinstance(cfg.default_voice, YandexVoiceEnum)
    allowed = VOICE_AMPLUA_COMPATIBILITY[cfg.default_voice]
    assert cfg.default_amplua in allowed
