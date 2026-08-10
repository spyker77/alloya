from unittest.mock import AsyncMock

from src.enums.assistant import YandexAmpluaEnum, YandexVoiceEnum
from src.services import voice_preview


async def test_synthesizes_given_text_with_voice_and_role(monkeypatch):
    synth = AsyncMock(return_value=b"ID3_MP3")
    monkeypatch.setattr(voice_preview, "synthesize_preview_clip", synth)

    audio = await voice_preview.synthesize_preview(YandexVoiceEnum.KIRILL, YandexAmpluaEnum.STRICT, "Привет, доктор")

    assert audio == b"ID3_MP3"
    synth.assert_awaited_once_with("Привет, доктор", "kirill", "strict")


async def test_synthesis_failure_returns_none(monkeypatch):
    monkeypatch.setattr(voice_preview, "synthesize_preview_clip", AsyncMock(side_effect=RuntimeError("boom")))

    audio = await voice_preview.synthesize_preview(YandexVoiceEnum.MARINA, YandexAmpluaEnum.NEUTRAL, "текст")

    assert audio is None
