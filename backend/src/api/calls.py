import contextlib
import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status

from src.config import CONFIG
from src.dependencies import (
    CallSessionSvc,
    CallSvc,
    InternalOnly,
    JwtUser,
    PhoneNumberSvc,
    WorkspaceAdmin,
    WorkspaceMember,
    WorkspaceUser,
)
from src.enums.common import LanguageEnum
from src.enums.telephony import CallDirectionEnum, CallStatusEnum
from src.infrastructure.redis import redis_context
from src.infrastructure.storage import get_file_url
from src.schemas.call import (
    CallListResponse,
    CallResponse,
    CallStatusResponse,
    HangupResponse,
    LiveCallData,
    QueueStatus,
    RecordingResponse,
)
from src.schemas.dial import DemoCallRequest, DemoCallResponse, DialRequest, DialResponse
from src.schemas.live_events import LiveWhisperRequest
from src.security.bot_traps import looks_like_bot
from src.security.destination_filter import allowed_country_codes_phrase, looks_like_bad_destination
from src.security.jwt import create_demo_token
from src.services.billing import can_workspace_make_calls
from src.services.demo import (
    DEMO_ASSISTANT_NAME,
    DemoAssistantInfo,
    get_demo_context_addendum,
    get_demo_locale_overrides,
)
from src.services.live import LiveConnectionManager
from src.taskiq.tasks.call import process_call_task

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/calls", tags=["calls"])


@router.get("")
async def list_calls(
    user: WorkspaceUser,
    call_service: CallSvc,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None, max_length=100),
    status: CallStatusEnum | None = Query(None),
    direction: CallDirectionEnum | None = Query(None),
    assistant_id: UUID | None = Query(None),
) -> CallListResponse:
    """
    Возвращает постраничный список звонков рабочего пространства. Поддерживает
    поиск по номеру и фильтры по статусу, направлению и ассистенту. Сортировка —
    от новых к старым.
    """
    calls, total = await call_service.list_calls_for_workspace(
        user.workspace_id,
        page,
        page_size,
        search=search,
        status=status,
        direction=direction,
        assistant_id=assistant_id,
    )

    return CallListResponse(items=calls, total=total, page=page, page_size=page_size)


@router.get("/live")
async def get_live_calls(
    user: WorkspaceUser,
    session_service: CallSessionSvc,
) -> list[LiveCallData]:
    """
    Возвращает текущие активные звонки рабочего пространства. Для потокового
    приёма событий — подпишитесь на live-WebSocket.
    """
    return await session_service.get_all_active_sessions_with_call_data(user.workspace_id)


@router.get("/queue")
async def get_queue_status(
    user: WorkspaceUser,
    call_service: CallSvc,
) -> QueueStatus:
    """Возвращает агрегированные счётчики очереди набора (pending / processing) и среднее время ожидания."""
    return await call_service.get_queue_stats()


@router.post("/dial")
async def queue_dial_request(
    dial_request: DialRequest,
    user: WorkspaceMember,
    call_service: CallSvc,
    phone_service: PhoneNumberSvc,
) -> DialResponse:
    """
    Ставит исходящий звонок в очередь. Требует активного биллинга и свободного
    номера в рабочем пространстве. Возвращает `call_id`; финальный статус
    приходит асинхронно — опрашивайте статус звонка или подпишитесь на
    live-поток.
    """
    assistant_config = await call_service.load_assistant_config(dial_request.assistant_id, user.workspace_id)

    if not assistant_config:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Ассистент {dial_request.assistant_id} не найден",
        )

    # Check billing eligibility before allocating resources.
    allowed, reason = await can_workspace_make_calls(user.workspace_id)
    if not allowed:
        raise HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED, detail=reason)

    # Select an available phone number for outbound call.
    phone_record, _unavailable_reason = await phone_service.get_available_phone_for_workspace(user.workspace_id)
    if not phone_record:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="В рабочем пространстве нет подключённых номеров. Добавьте номер телефона.",
        )

    try:
        # Create call record first.
        call = await call_service.create_outbound_call(
            called_number=dial_request.called_number,
            outgoing_number=phone_record.phone_number,
            assistant_id=dial_request.assistant_id,
            assistant_config=assistant_config,
            phone_number_id=phone_record.id,
        )

        # Queue the call using TaskIQ.
        await process_call_task.kiq(str(call.id))

        logger.info(f"Queued call {call.id} via phone {phone_record.id}")

        return DialResponse(
            call_id=call.id,
            status=CallStatusEnum.QUEUED,
            message=f"Звонок на {dial_request.called_number} поставлен в очередь",
        )

    except HTTPException:
        # Re-raise HTTP exceptions as-is (they're already handled above).
        raise

    except Exception as e:
        logger.exception("Error queuing dial request")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не удалось поставить звонок в очередь. Попробуйте снова.",
        ) from e


@router.post("/test")
async def queue_test_call(
    request: DialRequest,
    user: JwtUser,
    call_service: CallSvc,
) -> DialResponse:
    """
    Делает тестовый звонок на номер из профиля пользователя — минуя биллинг и
    пул номеров рабочего пространства. Предназначен для проверки настроек
    ассистента, не для продакшн-обзвона.
    """
    if not CONFIG.TWILIO_TEST_CALL_PHONE_NUMBER:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Тестовые звонки не настроены")

    assistant_config = await call_service.load_assistant_config(request.assistant_id, user.workspace_id)
    if not assistant_config:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Ассистент {request.assistant_id} не найден")

    try:
        call = await call_service.create_outbound_call(
            called_number=request.called_number,
            outgoing_number=CONFIG.TWILIO_TEST_CALL_PHONE_NUMBER,
            assistant_id=request.assistant_id,
            assistant_config=assistant_config,
            phone_number_id=None,
        )

        await process_call_task.kiq(str(call.id))

        logger.info(f"Queued test call {call.id} via platform number")

        return DialResponse(
            call_id=call.id,
            status=CallStatusEnum.QUEUED,
            message=f"Тестовый звонок на {request.called_number} поставлен в очередь",
        )

    except HTTPException:
        raise

    except Exception as e:
        logger.exception("Error queuing test call")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не удалось поставить тестовый звонок в очередь. Попробуйте снова.",
        ) from e


@router.post("/demo", include_in_schema=False)
async def queue_demo_call(
    request_body: DemoCallRequest,
    request: Request,
    _: InternalOnly,
    call_service: CallSvc,
) -> DemoCallResponse:
    if reason := looks_like_bot(request_body):
        # Silent 503 — same shape as config-missing, no learning signal for bots.
        logger.warning(f"demo_call_dropped reason={reason}")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Демо-звонки временно недоступны")

    if reason := looks_like_bad_destination(request_body.phone_number):
        logger.warning(f"demo_call_destination_blocked reason={reason}")
        detail = (
            f"Демо доступно только для номеров с {allowed_country_codes_phrase()}."
            if reason == "country"
            else "Этот номер не поддерживается для демо."
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)

    if not CONFIG.TWILIO_TEST_CALL_PHONE_NUMBER:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Демо-звонки не настроены")

    demo_info: DemoAssistantInfo | None = getattr(request.app.state, "demo_assistant", None)
    if not demo_info:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Демо-ассистент не настроен")

    assistant_config = await call_service.load_assistant_config(demo_info.assistant_id, demo_info.workspace_id)
    if not assistant_config:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Демо-ассистент не найден")

    # Enrich the in-memory config snapshot before creating the call.
    # These mutations do not affect the DB row.
    # 0. Inject the assistant's persona so the LLM knows its own name.
    assistant_config.system_prompt += (
        f"\n\n## Идентичность\n\nВаше имя — **{DEMO_ASSISTANT_NAME}**. "
        "Всегда представляйтесь этим именем, когда спрашивают, кто вы."
    )
    # 1. Append vertical-specific context to the system prompt (if provided).
    addendum = get_demo_context_addendum(request_body.context)
    if addendum:
        assistant_config.system_prompt += "\n\n" + addendum
    # 2. Match greeting and language to the visitor's locale.
    if request_body.locale:
        with contextlib.suppress(ValueError):
            locale_lang = LanguageEnum(request_body.locale)
            assistant_config.language = locale_lang
            overrides = get_demo_locale_overrides(locale_lang)
            if overrides:
                assistant_config.first_message = overrides["first_message"]
                if assistant_config.recording_consent_message:
                    assistant_config.recording_consent_message = overrides["recording_consent_message"]

    try:
        call = await call_service.create_outbound_call(
            called_number=request_body.phone_number,
            outgoing_number=CONFIG.TWILIO_TEST_CALL_PHONE_NUMBER,
            assistant_id=demo_info.assistant_id,
            assistant_config=assistant_config,
            phone_number_id=None,
        )

        await process_call_task.kiq(str(call.id))

        ws_token = create_demo_token(call.id)

        logger.info(f"Queued demo call {call.id}")

        return DemoCallResponse(
            status=CallStatusEnum.QUEUED,
            message="Демо-звонок поставлен в очередь. Скоро позвоним.",
            call_id=str(call.id),
            ws_token=ws_token,
        )

    except HTTPException:
        raise

    except Exception as e:
        logger.exception("Error queuing demo call")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не удалось инициировать демо-звонок. Попробуйте снова.",
        ) from e


@router.get("/{call_id}/status")
async def get_call_status(
    call_id: UUID,
    user: WorkspaceUser,
    call_service: CallSvc,
) -> CallStatusResponse:
    """
    Возвращает минимальный статус звонка: текущее состояние, длительность,
    причину завершения. Облегчённая версия — подходит для опроса в ожидании
    завершения.
    """
    call = await call_service.get_call_for_workspace(call_id, user.workspace_id)

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")

    return call


@router.get("/{call_id}/recording")
async def get_call_recording(
    call_id: UUID,
    user: WorkspaceUser,
    call_service: CallSvc,
) -> RecordingResponse:
    """
    Возвращает подписанный URL для скачивания аудиозаписи звонка. Ссылка
    действует ограниченное время; для звонков без сохранённой записи
    возвращается ошибка «не найдено».
    """
    call = await call_service.get_call_for_workspace(call_id, user.workspace_id)

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")

    if not call.recording_key:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Для этого звонка нет записи")

    # TTL governed by ``PRESIGNED_URL_TTL_SECONDS`` in ``infrastructure/storage.py``.
    url = await get_file_url(call.recording_key)
    if not url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Файл записи не найден в хранилище")

    return RecordingResponse(url=url)


@router.get("/{call_id}")
async def get_call(
    call_id: UUID,
    user: WorkspaceUser,
    call_service: CallSvc,
) -> CallResponse:
    """Возвращает полную информацию о звонке: метаданные, транскрипция, результаты ИИ-анализа, ссылка на запись."""
    call = await call_service.get_call_for_workspace(call_id, user.workspace_id)

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")

    return call


@router.post("/{call_id}/hangup")
async def hangup_call(
    call_id: UUID,
    user: WorkspaceMember,
    call_service: CallSvc,
) -> HangupResponse:
    """Завершает активный (идущий) звонок. Звонки, которые ещё не начались, отменяются через отдельный эндпоинт."""
    call = await call_service.get_call_for_workspace(call_id, user.workspace_id)

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")

    if call.status != CallStatusEnum.PROCESSING:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Звонок не в процессе")

    if not call.call_sid:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Call SID недоступен для завершения")

    return await call_service.hangup_call(call)


@router.post("/{call_id}/cancel")
async def cancel_call(
    call_id: UUID,
    user: WorkspaceMember,
    call_service: CallSvc,
) -> CallResponse:
    """Отменяет запланированный или ожидающий звонок. Активные (идущие) звонки завершаются через отдельный эндпоинт."""
    call = await call_service.get_call_for_workspace(call_id, user.workspace_id)

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")

    cancellable_statuses = {CallStatusEnum.SCHEDULED, CallStatusEnum.QUEUED}
    if call.status not in cancellable_statuses:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Нельзя отменить звонок в статусе «{call.status}». Отменить можно только запланированные или ожидающие звонки.",
        )

    return await call_service.cancel_call(call)


@router.post("/{call_id}/whisper")
async def send_whisper(
    call_id: UUID,
    body: LiveWhisperRequest,
    user: WorkspaceAdmin,
    call_service: CallSvc,
):
    """
    Отправляет подсказку («whisper») ассистенту во время активного звонка —
    попадает в контекст модели, но не озвучивается клиенту. Доступно только
    пока звонок идёт.
    """
    call = await call_service.get_call_for_workspace(call_id, user.workspace_id)

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")

    if call.status != CallStatusEnum.PROCESSING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Whisper доступен только для активных звонков",
        )

    # Publish whisper to the call's Redis channel (picked up by the call handler).
    async with redis_context() as redis:
        channel = f"{LiveConnectionManager.WHISPER_CHANNEL_PREFIX}{call_id}"
        await redis.publish(channel, body.text)

    return {"success": True}
