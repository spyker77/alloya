import re

import pytest

from src.enums.assistant import AgentRoleEnum, BuiltinToolEnum, FirstMessageModeEnum
from src.enums.common import LanguageEnum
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
    # All roles target Russian-speaking SMBs — the prompt must be written in Russian
    # so end users can read/customize it and the LLM follows instructions in the
    # same language it speaks.
    cfg = ROLE_CONFIGS[role]
    assert CYRILLIC_RE.search(cfg.default_prompt), f"{role.value} prompt has no Cyrillic text"


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_prompt_mentions_each_enabled_tool(role):
    # Behavioral guidance about WHEN to use a tool belongs in the role prompt.
    # If a tool is enabled but the prompt never names it, the AI has no cue to
    # invoke it — regressing the whole point of enabling it.
    cfg = ROLE_CONFIGS[role]
    for tool in cfg.default_enabled_builtin_tools:
        assert tool.value in cfg.default_prompt, f"{role.value} enables {tool.value} but the prompt never mentions it"


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_language_is_russian(role):
    # Product is Russian-first; all role defaults must match.
    cfg = ROLE_CONFIGS[role]
    assert cfg.default_language == LanguageEnum.RU


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_first_message_matches_mode(role):
    cfg = ROLE_CONFIGS[role]
    if cfg.default_first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST:
        assert cfg.default_first_message
        assert CYRILLIC_RE.search(cfg.default_first_message), f"{role.value} speaks first but greeting is not Russian"
    # user-speaks-first roles may have None or empty; no assertion on content.


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_auto_retry_matches_call_direction(role):
    # Inbound-only roles cannot retry (no original outbound call to retry).
    # Outbound roles should have retry enabled by default.
    cfg = ROLE_CONFIGS[role]
    if role in INBOUND_ONLY_ROLES:
        assert cfg.default_auto_retry_enabled is False
    else:
        assert cfg.default_auto_retry_enabled is True


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_retry_params_within_schema_bounds(role):
    # These bounds mirror AssistantCreate validators (1-10 attempts, 1-1440 minutes).
    cfg = ROLE_CONFIGS[role]
    assert 1 <= cfg.default_max_retry_attempts <= 10
    assert 1 <= cfg.default_retry_delay_minutes <= 1440


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_tools_are_valid_enum_values(role):
    cfg = ROLE_CONFIGS[role]
    for tool in cfg.default_enabled_builtin_tools:
        assert isinstance(tool, BuiltinToolEnum)


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_temperature_within_sensible_bounds(role):
    # AssistantCreate validator enforces 0.0-1.0; role defaults should fit.
    cfg = ROLE_CONFIGS[role]
    assert 0.0 <= cfg.default_temperature <= 1.0


@pytest.mark.parametrize("role", list(AgentRoleEnum))
def test_role_duration_and_timeouts_positive(role):
    cfg = ROLE_CONFIGS[role]
    assert cfg.default_silence_timeout_seconds > 0
    assert cfg.default_max_duration_seconds > 0
    # Max call duration must exceed silence timeout (otherwise silence timeout
    # can never fire before the hard cap).
    assert cfg.default_max_duration_seconds > cfg.default_silence_timeout_seconds
