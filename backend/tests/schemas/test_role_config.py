import re

import pytest

from src.enums.assistant import (
    VOICE_AMPLUA_COMPATIBILITY,
    AgentRoleEnum,
    BuiltinToolEnum,
    FirstMessageModeEnum,
    YandexVoiceEnum,
)
from src.schemas.role_config import ROLE_CONFIGS

# Roles that handle inbound calls only (never dial out). Auto-retry on missed
# calls makes no sense for these since there's no prior outbound attempt.
INBOUND_ONLY_ROLES = {AgentRoleEnum.SUPPORT_AGENT, AgentRoleEnum.CUSTOM}

CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_has_config(role):
    assert role in ROLE_CONFIGS


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_has_non_empty_prompt(role):
    cfg = ROLE_CONFIGS[role]
    assert cfg.default_prompt
    assert len(cfg.default_prompt) > 100  # substantial guidance, not a placeholder


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_prompt_is_russian(role):
    cfg = ROLE_CONFIGS[role]
    assert CYRILLIC_RE.search(cfg.default_prompt), f"{role.value} prompt has no Cyrillic text"


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_prompt_has_no_internal_tool_names(role):
    cfg = ROLE_CONFIGS[role]
    leaked = re.compile(r"`[a-z][a-z_]+`").findall(cfg.default_prompt)
    assert not leaked, f"{role.value} prompt leaks internal tool identifier(s): {leaked}"


UNTOOLED_ACTION_PROMISES = ("отправлю", "вышлю", "пришлю", "отправь письмо", "отправь на почту", "удалю ваш номер")


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_prompt_never_promises_an_action_no_tool_performs(role):
    prompt = ROLE_CONFIGS[role].default_prompt.lower()

    promised = [phrase for phrase in UNTOOLED_ACTION_PROMISES if phrase in prompt]

    assert not promised


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_first_message_matches_mode(role):
    cfg = ROLE_CONFIGS[role]
    if cfg.default_first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST:
        assert cfg.default_first_message
        assert CYRILLIC_RE.search(cfg.default_first_message), f"{role.value} speaks first but greeting is not Russian"
    # user-speaks-first roles may have None or empty; no assertion on content.


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_tools_are_valid_enum_values(role):
    cfg = ROLE_CONFIGS[role]
    for tool in cfg.default_enabled_builtin_tools:
        assert isinstance(tool, BuiltinToolEnum)


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_default_amplua_compatible_with_default_voice(role):
    cfg = ROLE_CONFIGS[role]
    assert isinstance(cfg.default_voice, YandexVoiceEnum), (
        f"{role.value}: expected Yandex voice, got {cfg.default_voice!r}"
    )
    allowed = VOICE_AMPLUA_COMPATIBILITY[cfg.default_voice]
    assert cfg.default_amplua in allowed, (
        f"{role.value}: amplua {cfg.default_amplua.value} not in {sorted(a.value for a in allowed)} "
        f"for voice {cfg.default_voice.value}"
    )
