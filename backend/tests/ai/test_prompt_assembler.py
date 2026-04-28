import pytest

from src.ai.prompt_assembler import _TRANSFER_RULES, _VOICE_RULES_BASE, assemble_system_prompt
from src.ai.tool_definitions import (
    SCHEDULE_CALLBACK,
    SEARCH_KNOWLEDGE,
    SEND_DTMF,
    SEND_NOTIFICATION_EMAIL,
    SEND_SMS,
    TRANSFER_CALL,
)
from src.enums.assistant import BuiltinToolEnum


def test_voice_rules_always_present():
    result = assemble_system_prompt("Be a helpful bot.", [], has_knowledge_base=False, custom_tools=None)
    assert "## Базовые правила речи" in result


def test_voice_rules_constants_have_required_sections():
    for section in (
        "### Как говорить",
        "### Как произносить",
        "### Работа с инструментами",
        "### Завершение разговора",
    ):
        assert section in _VOICE_RULES_BASE
    assert "### Перевод звонка" in _TRANSFER_RULES


def test_voice_rules_end_with_separator():
    result = assemble_system_prompt("Hello.", [], has_knowledge_base=False, custom_tools=None)
    assert "---" in result


def test_callback_not_in_base_voice_rules():
    assert "обратн" not in _VOICE_RULES_BASE.lower()


def test_transfer_section_included_when_enabled():
    result = assemble_system_prompt("Hello.", [BuiltinToolEnum.TRANSFER], has_knowledge_base=False, custom_tools=None)
    assert "### Перевод звонка" in result
    assert "`transfer_call`" in result


@pytest.mark.parametrize("tools", [[], [BuiltinToolEnum.SMS], [BuiltinToolEnum.DTMF]])
def test_transfer_section_omitted_when_not_enabled(tools):
    result = assemble_system_prompt("Hello.", tools, has_knowledge_base=False, custom_tools=None)
    assert "### Перевод звонка" not in result


@pytest.mark.parametrize(
    ("tool", "tool_def"),
    [
        (BuiltinToolEnum.TRANSFER, TRANSFER_CALL),
        (BuiltinToolEnum.SMS, SEND_SMS),
        (BuiltinToolEnum.DTMF, SEND_DTMF),
        (BuiltinToolEnum.SCHEDULE_CALLBACK, SCHEDULE_CALLBACK),
        (BuiltinToolEnum.SEND_NOTIFICATION_EMAIL, SEND_NOTIFICATION_EMAIL),
    ],
)
def test_builtin_tool_declared_when_enabled(tool, tool_def):
    result = assemble_system_prompt("Hello.", [tool], has_knowledge_base=False, custom_tools=None)
    assert f"**{tool_def.name}**" in result
    assert tool_def.description in result


@pytest.mark.parametrize(
    ("tool", "tool_def"),
    [
        (BuiltinToolEnum.TRANSFER, TRANSFER_CALL),
        (BuiltinToolEnum.SMS, SEND_SMS),
        (BuiltinToolEnum.DTMF, SEND_DTMF),
        (BuiltinToolEnum.SCHEDULE_CALLBACK, SCHEDULE_CALLBACK),
        (BuiltinToolEnum.SEND_NOTIFICATION_EMAIL, SEND_NOTIFICATION_EMAIL),
    ],
)
def test_builtin_tool_omitted_when_not_enabled(tool, tool_def):
    others = [t for t in BuiltinToolEnum if t != tool]
    result = assemble_system_prompt("Hello.", others, has_knowledge_base=False, custom_tools=None)
    assert f"**{tool_def.name}**" not in result


def test_all_builtin_tools_declared_together():
    result = assemble_system_prompt("Hello.", list(BuiltinToolEnum), has_knowledge_base=False, custom_tools=None)
    assert f"**{TRANSFER_CALL.name}**" in result
    assert f"**{SEND_SMS.name}**" in result
    assert f"**{SEND_DTMF.name}**" in result
    assert f"**{SCHEDULE_CALLBACK.name}**" in result
    assert f"**{SEND_NOTIFICATION_EMAIL.name}**" in result


def test_no_capabilities_section_when_nothing_enabled():
    result = assemble_system_prompt("Hello.", [], has_knowledge_base=False, custom_tools=None)
    assert "## Доступные возможности" not in result


def test_knowledge_base_declared_when_available():
    result = assemble_system_prompt("Hello.", [], has_knowledge_base=True, custom_tools=None)
    assert f"**{SEARCH_KNOWLEDGE.name}**" in result
    assert SEARCH_KNOWLEDGE.description in result


def test_knowledge_base_omitted_when_unavailable():
    result = assemble_system_prompt("Hello.", [], has_knowledge_base=False, custom_tools=None)
    assert SEARCH_KNOWLEDGE.name not in result


def test_custom_tool_declared_with_description():
    tools = [
        {
            "type": "function",
            "function": {
                "name": "check_inventory",
                "description": "Check product availability in the warehouse.",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    result = assemble_system_prompt("Hello.", [], has_knowledge_base=False, custom_tools=tools)
    assert "**check_inventory**" in result
    assert "Check product availability" in result


def test_custom_tool_declared_without_description():
    tools = [{"type": "function", "function": {"name": "ping", "description": ""}}]
    result = assemble_system_prompt("Hello.", [], has_knowledge_base=False, custom_tools=tools)
    assert "**ping**" in result


def test_multiple_custom_tools_all_listed():
    tools = [
        {"type": "function", "function": {"name": "tool_a", "description": "Does A."}},
        {"type": "function", "function": {"name": "tool_b", "description": "Does B."}},
    ]
    result = assemble_system_prompt("Hello.", [], has_knowledge_base=False, custom_tools=tools)
    assert "**tool_a**" in result
    assert "**tool_b**" in result


def test_malformed_tool_missing_function_key():
    tools = [{"type": "function"}]
    result = assemble_system_prompt("Hello.", [], has_knowledge_base=False, custom_tools=tools)
    assert "**unknown**" in result


def test_empty_custom_tools_no_capabilities_section():
    result = assemble_system_prompt("Hello.", [], has_knowledge_base=False, custom_tools=[])
    assert "## Доступные возможности" not in result


def test_user_prompt_appended():
    result = assemble_system_prompt(
        "## Role: Sales Agent\n\nYou sell things.", [], has_knowledge_base=False, custom_tools=None
    )
    assert "## Role: Sales Agent" in result
    assert "You sell things." in result


def test_empty_user_prompt():
    result = assemble_system_prompt("", [], has_knowledge_base=False, custom_tools=None)
    assert "## Базовые правила речи" in result


def test_section_ordering_voice_capabilities_user():
    result = assemble_system_prompt(
        "## Role: Support Agent\n\nHelp the customer.",
        [BuiltinToolEnum.TRANSFER],
        has_knowledge_base=True,
        custom_tools=None,
    )
    voice_idx = result.index("## Базовые правила речи")
    cap_idx = result.index("## Доступные возможности")
    user_idx = result.index("## Role: Support Agent")
    assert voice_idx < cap_idx < user_idx


def test_full_assembly_with_all_features():
    tools = [{"type": "function", "function": {"name": "lookup_order", "description": "Find order status."}}]

    result = assemble_system_prompt(
        "## Role: Support Agent\n\nHelp the customer.",
        [BuiltinToolEnum.TRANSFER, BuiltinToolEnum.SMS],
        has_knowledge_base=True,
        custom_tools=tools,
    )

    assert "## Базовые правила речи" in result
    assert "### Перевод звонка" in result
    assert "## Доступные возможности" in result
    assert f"**{TRANSFER_CALL.name}**" in result
    assert f"**{SEND_SMS.name}**" in result
    assert f"**{SEARCH_KNOWLEDGE.name}**" in result
    assert "**lookup_order**" in result
    assert "## Role: Support Agent" in result


def test_minimal_prompt_no_capabilities():
    result = assemble_system_prompt("Just chat.", [], has_knowledge_base=False, custom_tools=None)
    assert "## Базовые правила речи" in result
    assert "## Доступные возможности" not in result
    assert "Just chat." in result
