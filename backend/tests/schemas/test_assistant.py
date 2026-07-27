import pytest
from pydantic import ValidationError

from src.enums.assistant import (
    VOICE_AMPLUA_COMPATIBILITY,
    YandexAmpluaEnum,
    YandexVoiceEnum,
    default_amplua_for_voice,
)
from src.schemas.assistant import AssistantCreate, AssistantUpdate

_BASE = {
    "name": "Тест",
    "system_prompt": "x" * 20,
    "first_message_mode": "user-speaks-first",
    "recording_enabled": False,
}


def _payload(**overrides) -> dict:
    data = {**_BASE, "voice": "marina", "amplua": "neutral"}
    data.update(overrides)
    return data


def test_default_amplua_neutral_with_compatible_voice_passes():
    a = AssistantCreate(**_payload())
    assert a.amplua == YandexAmpluaEnum.NEUTRAL


def test_explicit_compatible_voice_amplua_passes():
    a = AssistantCreate(**_payload(voice="dasha", amplua="good"))
    assert a.voice == YandexVoiceEnum.DASHA
    assert a.amplua == YandexAmpluaEnum.GOOD


def test_incompatible_voice_amplua_raises():
    with pytest.raises(ValidationError) as exc_info:
        AssistantCreate(**_payload(voice="zahar", amplua="whisper"))
    msg = str(exc_info.value)
    assert "whisper" in msg
    assert "zahar" in msg
    assert "не поддерживается" in msg


def test_whisper_only_on_marina():
    AssistantCreate(**_payload(voice="marina", amplua="whisper"))
    with pytest.raises(ValidationError):
        AssistantCreate(**_payload(voice="dasha", amplua="whisper"))


def test_masha_lacks_neutral_requires_explicit_amplua():
    with pytest.raises(ValidationError):
        AssistantCreate(**_payload(voice="masha", amplua="neutral"))
    AssistantCreate(**_payload(voice="masha", amplua="good"))


def test_openai_voice_skips_amplua_validation():
    a = AssistantCreate(**_payload(voice="alloy", amplua="whisper"))
    assert a.voice.value == "alloy"


@pytest.mark.parametrize("voice", list(YandexVoiceEnum))
def test_each_voice_default_amplua_is_compatible(voice):
    default = default_amplua_for_voice(voice)
    AssistantCreate(**_payload(voice=voice.value, amplua=default.value))


def test_compatibility_map_covers_every_yandex_voice():
    assert set(VOICE_AMPLUA_COMPATIBILITY.keys()) == set(YandexVoiceEnum)


def test_every_compatibility_value_is_a_known_amplua():
    for allowed in VOICE_AMPLUA_COMPATIBILITY.values():
        for amplua in allowed:
            assert isinstance(amplua, YandexAmpluaEnum)


def test_union_of_compatibility_equals_full_amplua_enum():
    seen: set[YandexAmpluaEnum] = set()
    for allowed in VOICE_AMPLUA_COMPATIBILITY.values():
        seen |= allowed
    assert seen == set(YandexAmpluaEnum)


def test_update_with_voice_only_skips_validation():
    u = AssistantUpdate(voice="dasha")
    assert u.voice == YandexVoiceEnum.DASHA
    assert u.amplua is None


def test_update_with_amplua_only_skips_validation():
    u = AssistantUpdate(amplua="good")
    assert u.amplua == YandexAmpluaEnum.GOOD
    assert u.voice is None


def test_update_with_both_voice_and_amplua_validates():
    AssistantUpdate(voice="dasha", amplua="good")
    with pytest.raises(ValidationError):
        AssistantUpdate(voice="zahar", amplua="evil")


def test_create_rejects_an_unknown_builtin_tool():
    with pytest.raises(ValidationError):
        AssistantCreate(**_payload(enabled_builtin_tools=["transfer", "send_notification_email"]))


def test_transfer_requires_a_forward_number():
    with pytest.raises(ValidationError, match="forward_phone_number is required"):
        AssistantCreate(**_payload(enabled_builtin_tools=["transfer"]))


def test_transfer_with_a_forward_number_is_accepted():
    created = AssistantCreate(**_payload(enabled_builtin_tools=["transfer"], forward_phone_number="+79991234567"))
    assert created.forward_phone_number == "+79991234567"


def test_update_rejects_enabling_transfer_without_a_number():
    with pytest.raises(ValidationError, match="forward_phone_number is required"):
        AssistantUpdate(enabled_builtin_tools=["transfer"])


def test_update_without_the_tool_list_is_not_judged():
    assert AssistantUpdate(name="Регистратура").enabled_builtin_tools is None


CUSTOM_TOOL = {
    "type": "function",
    "function": {
        "name": "book_slot",
        "description": "Записать клиента на приём",
        "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    },
    "server": {"url": "https://example.com/hook"},
}


def test_valid_custom_tool_is_accepted():
    assert AssistantCreate(**_payload(tools=[CUSTOM_TOOL])).tools == [CUSTOM_TOOL]


@pytest.mark.parametrize(
    "tool,because",
    [
        (
            {"type": "function", "name": "book_slot", "description": "d"},
            "flat shape was advertised then answered not_configured",
        ),
        (
            {"type": "function", "function": {"description": "d"}},
            "a missing name raised inside initialize_session and killed every call",
        ),
        ({**CUSTOM_TOOL, "server": {"url": "ftp://nope"}}, "a non-http webhook is unreachable"),
        (
            {"type": "function", "function": {"name": "book slot", "description": "d"}},
            "the provider rejects a name with spaces",
        ),
    ],
)
def test_malformed_custom_tool_is_rejected_at_save(tool, because):
    with pytest.raises(ValidationError):
        AssistantCreate(**_payload(tools=[tool]))


def test_rejection_names_the_offending_tool_and_field():
    with pytest.raises(ValidationError) as exc:
        AssistantCreate(**_payload(tools=[{"type": "function", "function": {"name": "book_slot"}}]))

    assert "book_slot" in str(exc.value) and "description" in str(exc.value)


def test_update_validates_tools_too():
    with pytest.raises(ValidationError):
        AssistantUpdate(tools=[{"type": "function", "name": "flat"}])
