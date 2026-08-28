import logging
from uuid import UUID

from src.ai.models import SYNTHESIS_MODEL, Unit, synthesis_requests
from src.enums.assistant import YandexAmpluaEnum, YandexVoiceEnum
from src.enums.billing import CostCategoryEnum
from src.infrastructure.speechkit import synthesize_preview_clip
from src.services.cost_tracking import CostService

logger = logging.getLogger(__name__)

SAMPLE_PHRASE = "Здравствуйте! Спасибо, что позвонили. Подскажите, чем я могу вам помочь?"
MAX_PREVIEW_CHARS = 250  # Yandex tts/v3/utteranceSynthesis rejects >250 chars with 400 "Too long text"


async def synthesize_preview(
    workspace_id: UUID,
    voice: YandexVoiceEnum,
    amplua: YandexAmpluaEnum,
    text: str,
) -> bytes | None:
    try:
        clip = await synthesize_preview_clip(text, voice.value, amplua.value)
    except Exception:
        logger.exception(f"Voice preview synthesis failed for {voice.value}/{amplua.value}")
        return None

    await CostService.record_cost(
        workspace_id,
        None,
        CostCategoryEnum.SPEECH_SYNTHESIS,
        SYNTHESIS_MODEL,
        {Unit.SYNTHESIS_REQUEST: synthesis_requests(text)},
        extra_detail={"surface": "voice_preview"},
    )
    return clip
