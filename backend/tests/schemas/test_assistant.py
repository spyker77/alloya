import pytest
from pydantic import ValidationError

from src.config import CONFIG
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
    data = {**_BASE, "voice": "sofia", "amplua": "casual"}
    data.update(overrides)
    return data


def test_default_amplua_with_compatible_voice_passes():
    a = AssistantCreate(**_payload())
    assert a.amplua == YandexAmpluaEnum.CASUAL


def test_explicit_compatible_voice_amplua_passes():
    a = AssistantCreate(**_payload(voice="sergey", amplua="sales"))
    assert a.voice == YandexVoiceEnum.SERGEY
    assert a.amplua == YandexAmpluaEnum.SALES


def test_incompatible_voice_amplua_raises():
    with pytest.raises(ValidationError) as exc_info:
        AssistantCreate(**_payload(voice="sofia", amplua="neutral"))

    assert "Выбранное амплуа не поддерживается этим голосом. Выберите другое амплуа" in str(exc_info.value)


def test_narrator_only_on_irina():
    AssistantCreate(**_payload(voice="irina", amplua="narrator"))
    with pytest.raises(ValidationError):
        AssistantCreate(**_payload(voice="sofia", amplua="narrator"))


def test_sofia_lacks_neutral():
    with pytest.raises(ValidationError):
        AssistantCreate(**_payload(voice="sofia", amplua="neutral"))
    AssistantCreate(**_payload(voice="sofia", amplua="support"))


def test_an_openai_voice_is_rejected_unless_an_openai_model_is_deployed(monkeypatch):
    with pytest.raises(ValidationError):
        AssistantCreate(**_payload(voice="alloy", amplua="casual"))

    monkeypatch.setattr(CONFIG, "REALTIME_MODEL", "gpt-realtime-2.1")
    a = AssistantCreate(**_payload(voice="alloy", amplua="casual"))

    assert a.voice.value == "alloy"


@pytest.mark.parametrize("voice", list(YandexVoiceEnum))
def test_each_voice_default_amplua_is_compatible(voice):
    default = default_amplua_for_voice(voice)
    AssistantCreate(**_payload(voice=voice.value, amplua=default.value))


def test_retired_voices_are_not_accepted_for_active_assistants():
    AssistantCreate(**_payload(voice="sofia", amplua="casual"))
    with pytest.raises(ValidationError):
        AssistantCreate(**_payload(voice="marina", amplua="neutral"))
    with pytest.raises(ValidationError):
        AssistantCreate(**_payload(voice="sofia", amplua="neutral"))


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
    u = AssistantUpdate(voice="vera")
    assert u.voice == YandexVoiceEnum.VERA
    assert u.amplua is None


def test_update_with_amplua_only_skips_validation():
    u = AssistantUpdate(amplua="sales")
    assert u.amplua == YandexAmpluaEnum.SALES
    assert u.voice is None


def test_create_rejects_an_unknown_builtin_tool():
    with pytest.raises(ValidationError):
        AssistantCreate(**_payload(enabled_builtin_tools=["transfer", "send_notification_email"]))


def test_transfer_requires_a_forward_number():
    with pytest.raises(ValidationError, match="Укажите номер для перевода"):
        AssistantCreate(**_payload(enabled_builtin_tools=["transfer"]))


def test_transfer_with_a_forward_number_is_accepted():
    created = AssistantCreate(**_payload(enabled_builtin_tools=["transfer"], forward_phone_number="+79991234567"))
    assert created.forward_phone_number == "+79991234567"


def test_update_without_the_tool_list_is_not_judged():
    assert AssistantUpdate(name="Регистратура").enabled_builtin_tools is None
