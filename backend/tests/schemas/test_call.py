import pytest
from pydantic import ValidationError

from src.enums.assistant import YandexVoiceEnum
from src.schemas.call import AssistantConfig

SNAPSHOT_REQUIRED_FIELDS = frozenset({"name", "raw_system_prompt", "system_prompt", "voice", "workspace_id"})

LEGACY_SNAPSHOT = {
    "workspace_id": "00000000-0000-0000-0000-000000000001",
    "name": "Ольга из справочной",
    "system_prompt": "Ты — ассистент.",
    "raw_system_prompt": "Ты — ассистент.",
    "voice": YandexVoiceEnum.ALENA.value,
}


def test_no_new_required_field_may_join_the_frozen_call_snapshot():
    required = {name for name, field in AssistantConfig.model_fields.items() if field.is_required()}

    assert required == SNAPSHOT_REQUIRED_FIELDS


def test_a_snapshot_written_before_today_still_parses():
    config = AssistantConfig(**LEGACY_SNAPSHOT)

    assert config.name == "Ольга из справочной"


def test_a_snapshot_missing_a_required_field_is_the_failure_this_guard_exists_for():
    incomplete = {k: v for k, v in LEGACY_SNAPSHOT.items() if k != "raw_system_prompt"}

    with pytest.raises(ValidationError):
        AssistantConfig(**incomplete)
