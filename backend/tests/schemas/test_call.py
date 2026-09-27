import pytest
from pydantic import ValidationError

from src.enums.assistant import RetiredYandexAmpluaEnum, RetiredYandexVoiceEnum, YandexAmpluaEnum, YandexVoiceEnum
from src.schemas.call import AssistantConfig, AssistantConfigSnapshot

SNAPSHOT_REQUIRED_FIELDS = frozenset({"name", "raw_system_prompt", "system_prompt", "voice", "workspace_id"})

LEGACY_SNAPSHOT = {
    "workspace_id": "00000000-0000-0000-0000-000000000001",
    "name": "Ольга из справочной",
    "system_prompt": "Ты — ассистент.",
    "raw_system_prompt": "Ты — ассистент.",
    "voice": "alena",
}


def test_no_new_required_field_may_join_the_frozen_call_snapshot():
    required = {name for name, field in AssistantConfig.model_fields.items() if field.is_required()}

    assert required == SNAPSHOT_REQUIRED_FIELDS


def test_a_snapshot_written_before_today_still_parses():
    config = AssistantConfigSnapshot(**LEGACY_SNAPSHOT)

    assert config.name == "Ольга из справочной"
    assert config.voice is RetiredYandexVoiceEnum.ALENA
    assert config.amplua is YandexAmpluaEnum.NEUTRAL


def test_a_historical_voice_is_readable_but_cannot_start_a_new_call():
    historical = {**LEGACY_SNAPSHOT, "amplua": "friendly"}
    assert AssistantConfigSnapshot(**historical).amplua is RetiredYandexAmpluaEnum.FRIENDLY
    current = {**historical, "voice": YandexVoiceEnum.SOFIA, "amplua": "casual"}
    assert AssistantConfig(**current).voice == YandexVoiceEnum.SOFIA
    for field in ("voice", "amplua"):
        with pytest.raises(ValidationError) as caught:
            AssistantConfig(**{**current, field: historical[field]})
        assert {error["loc"][0] for error in caught.value.errors()} == {field}


def test_a_historical_snapshot_still_rejects_unknown_voice_and_amplua_values():
    for field in ("voice", "amplua"):
        with pytest.raises(ValidationError):
            AssistantConfigSnapshot(**{**LEGACY_SNAPSHOT, field: "unknown"})


def test_a_snapshot_missing_a_required_field_is_the_failure_this_guard_exists_for():
    incomplete = {k: v for k, v in LEGACY_SNAPSHOT.items() if k != "raw_system_prompt"}

    with pytest.raises(ValidationError) as caught:
        AssistantConfigSnapshot(**incomplete)
    assert [(error["loc"], error["type"]) for error in caught.value.errors()] == [(("raw_system_prompt",), "missing")]
