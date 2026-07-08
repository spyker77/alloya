import logging

from src.enums.assistant import YandexAmpluaEnum, YandexVoiceEnum
from src.infrastructure.speechkit import synthesize_speech

logger = logging.getLogger(__name__)

SAMPLE_PHRASE = "Здравствуйте! Спасибо, что позвонили. Подскажите, чем я могу вам помочь?"
MAX_PREVIEW_CHARS = 250  # Yandex tts/v3/utteranceSynthesis rejects >250 chars with 400 "Too long text"


async def synthesize_preview(voice: YandexVoiceEnum, amplua: YandexAmpluaEnum, text: str) -> bytes | None:
    try:
        return await synthesize_speech(text, voice.value, amplua.value)
    except Exception:
        logger.exception(f"Voice preview synthesis failed for {voice.value}/{amplua.value}")
        return None
