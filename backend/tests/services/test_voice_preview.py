from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from src.ai.models import Unit
from src.enums.assistant import YandexAmpluaEnum, YandexVoiceEnum
from src.services import voice_preview


@pytest.mark.parametrize(
    "voice,amplua,model",
    [
        (YandexVoiceEnum.DENIS, YandexAmpluaEnum.NEUTRAL, "speechkit-livetts-v3"),
        (YandexVoiceEnum.SOFIA, YandexAmpluaEnum.CASUAL, "speechkit-livetts-v3"),
    ],
)
async def test_preview_cost_uses_its_voice_family(monkeypatch, voice, amplua, model):
    monkeypatch.setattr(voice_preview, "synthesize_preview_clip", AsyncMock(return_value=b"MP3"))
    recorded = AsyncMock()
    monkeypatch.setattr(voice_preview.CostService, "record_cost", recorded)
    await voice_preview.synthesize_preview(uuid4(), voice, amplua, "Привет")
    assert recorded.await_args.args[3:5] == (model, {Unit.SYNTHESIS_REQUEST: 1})


async def test_synthesizes_given_text_with_voice_and_role(monkeypatch):
    synth = AsyncMock(return_value=b"ID3_MP3")
    monkeypatch.setattr(voice_preview, "synthesize_preview_clip", synth)

    audio = await voice_preview.synthesize_preview(
        uuid4(),
        YandexVoiceEnum.DENIS,
        YandexAmpluaEnum.FORMAL,
        "Привет, доктор",
    )

    assert audio == b"ID3_MP3"
    synth.assert_awaited_once_with("Привет, доктор", "denis", "formal")


async def test_synthesis_failure_returns_none(monkeypatch):
    monkeypatch.setattr(voice_preview, "synthesize_preview_clip", AsyncMock(side_effect=RuntimeError("boom")))

    recorded = AsyncMock()
    monkeypatch.setattr(voice_preview.CostService, "record_cost", recorded)

    audio = await voice_preview.synthesize_preview(uuid4(), YandexVoiceEnum.SOFIA, YandexAmpluaEnum.CASUAL, "текст")

    recorded.assert_not_awaited()

    assert audio is None
