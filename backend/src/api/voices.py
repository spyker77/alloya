from fastapi import APIRouter, HTTPException, Query, Response, status

from src.ai.models import voices_for
from src.config import CONFIG
from src.dependencies import WorkspaceViewer
from src.enums.assistant import VOICE_AMPLUA_COMPATIBILITY, YandexAmpluaEnum, YandexVoiceEnum
from src.services.voice_preview import MAX_PREVIEW_CHARS, SAMPLE_PHRASE, synthesize_preview

router = APIRouter(prefix="/voices", tags=["voices"])


@router.get("")
async def list_voices(ws: WorkspaceViewer) -> list[str]:
    """Возвращает голоса, совместимые с текущей моделью звонков."""
    return list(voices_for(CONFIG.REALTIME_MODEL))


@router.get(
    "/samples/{voice}/{amplua}",
    responses={200: {"content": {"audio/mpeg": {"schema": {"type": "string", "format": "binary"}}}}},
    response_class=Response,
)
async def voice_sample(
    voice: YandexVoiceEnum,
    amplua: YandexAmpluaEnum,
    ws: WorkspaceViewer,
    text: str = Query(default=SAMPLE_PHRASE, min_length=1, max_length=MAX_PREVIEW_CHARS),
) -> Response:
    """
    MP3-озвучка фразы (по умолчанию — приветствие) выбранным голосом и амплуа —
    чтобы прослушать, как ассистент звучит именно на ваших словах.
    """
    if amplua not in VOICE_AMPLUA_COMPATIBILITY[voice]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Амплуа несовместимо с этим голосом")

    audio = await synthesize_preview(ws.workspace_id, voice, amplua, text)
    if not audio:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Не удалось сгенерировать образец голоса")

    return Response(content=audio, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=604800"})
