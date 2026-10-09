import logging
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi import status as status_codes

from src.config import CONFIG
from src.dependencies import (
    CallSessionSvc,
    CallSvc,
    Db,
    InternalOnly,
    VerifiedJwtMember,
    VerifiedMember,
    WorkspaceAdmin,
    WorkspaceMember,
    WorkspaceViewer,
)
from src.enums.telephony import CallDirectionEnum, CallStatusEnum, SentimentEnum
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
from src.schemas.live_events import LiveWhisperAvailabilityResponse, LiveWhisperRequest, LiveWhisperResponse
from src.security.bot_traps import looks_like_bot
from src.security.destination_filter import allowed_country_codes_phrase, looks_like_bad_destination
from src.security.jwt import create_demo_token
from src.services.billing import can_workspace_make_calls
from src.services.demo import (
    DEMO_ASSISTANT_NAME,
    DemoAssistantInfo,
    demo_quota_exceeded,
    get_demo_context_addendum,
)
from src.services.dial import (
    AssistantNotFound,
    BillingNotAllowed,
    ClientReferenceConflict,
    DestinationBlocked,
    DoNotCall,
    NoPhoneNumber,
    enqueue_call_or_discard,
    place_outbound_call,
)
from src.services.do_not_call import DO_NOT_CALL_DETAIL
from src.services.live import get_whisper_availability, publish_whisper

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/calls", tags=["calls"])


def _reject_blocked_destination(number: str, country_detail: str, premium_detail: str, log_event: str) -> None:
    reason = looks_like_bad_destination(number)
    if not reason:
        return
    logger.warning(f"{log_event} reason={reason}")
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=country_detail if reason == "country" else premium_detail,
    )


@router.get("")
async def list_calls(
    ws: WorkspaceViewer,
    call_service: CallSvc,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None, max_length=100),
    status: CallStatusEnum | None = Query(None),
    direction: CallDirectionEnum | None = Query(None),
    assistant_id: UUID | None = Query(None),
    sentiment: SentimentEnum | None = Query(None),
    updated_after: datetime | None = Query(None),
    updated_after_id: UUID | None = Query(None),
) -> CallListResponse:
    """
    Возвращает постраничный список звонков: поиск по номеру, ассистенту и тексту разговора,
    фильтры по статусу, направлению, ассистенту и настроению.
    """
    if updated_after is not None and search and search.strip():
        raise HTTPException(
            status_code=status_codes.HTTP_400_BAD_REQUEST,
            detail="search и updated_after несовместимы: поиск ранжирует по релевантности, курсор — по времени",
        )
    calls, total = await call_service.list_calls_for_workspace(
        ws.workspace_id,
        page,
        page_size,
        search=search,
        status=status,
        direction=direction,
        assistant_id=assistant_id,
        sentiment=sentiment,
        updated_after=updated_after,
        updated_after_id=updated_after_id,
    )

    return CallListResponse(items=calls, total=total, page=page, page_size=page_size)


@router.get("/live")
async def get_live_calls(ws: WorkspaceViewer, session_service: CallSessionSvc) -> list[LiveCallData]:
    """Возвращает текущие активные звонки. Для клиентов с API-ключом это замена live-WebSocket, который доступен только сессии дашборда."""
    return await session_service.get_all_active_sessions_with_call_data(ws.workspace_id)


@router.get("/queue")
async def get_queue_status(ws: WorkspaceViewer, call_service: CallSvc) -> QueueStatus:
    """Возвращает счётчики очереди исходящих звонков (ожидающие и выполняемые) и среднее время ожидания."""
    return await call_service.get_queue_stats(ws.workspace_id)


@router.post("/dial")
async def queue_dial_request(dial_request: DialRequest, ws: VerifiedMember, db: Db) -> DialResponse:
    """
    Ставит исходящий звонок в очередь. Возвращает `call_id`; финальный статус приходит
    асинхронно — опрашивайте `GET /calls/{call_id}`. `phone_number_id` выбирает номер
    для звонка, `client_reference` делает повторный запрос идемпотентным. `context` — вводная
    именно для этого звонка (зачем звоним, что сообщить): ассистент передаст её своими словами.
    """
    try:
        call = await place_outbound_call(
            db,
            ws.workspace_id,
            dial_request.called_number,
            dial_request.assistant_id,
            phone_number_id=dial_request.phone_number_id,
            client_reference=dial_request.client_reference,
            context=dial_request.context,
        )
    except DestinationBlocked as e:
        logger.warning(f"dial_destination_blocked reason={e.reason}")
        detail = (
            f"Звонки доступны только на номера с {allowed_country_codes_phrase()}"
            if e.reason == "country"
            else "Звонки на этот номер не поддерживаются"
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from e
    except DoNotCall as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=DO_NOT_CALL_DETAIL) from e
    except AssistantNotFound as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Ассистент {dial_request.assistant_id} не найден"
        ) from e
    except ClientReferenceConflict as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"client_reference уже использован звонком {e.existing_call_id} с другими параметрами",
        ) from e
    except BillingNotAllowed as e:
        raise HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED, detail=e.reason) from e
    except NoPhoneNumber as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="В рабочем пространстве нет подключённых номеров. Добавьте номер телефона",
        ) from e
    except Exception as e:
        logger.exception("Error queuing dial request")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не удалось поставить звонок в очередь. Попробуйте снова",
        ) from e

    return DialResponse(
        call_id=call.id,
        status=call.status,
        message=(
            f"Звонок на {dial_request.called_number} поставлен в очередь"
            if call.status is CallStatusEnum.QUEUED
            else "Звонок уже зарегистрирован"
        ),
    )


@router.post("/test")
async def queue_test_call(request: DialRequest, ws: VerifiedJwtMember, call_service: CallSvc) -> DialResponse:
    """
    Делает тестовый звонок на указанный номер через платформенный номер, минуя пул номеров
    рабочего пространства. Расходует минуты пакета, но никогда не тарифицируется сверх него:
    пакет и есть лимит тестов. Требует активного биллинга (как обычный звонок). Предназначен
    для проверки настроек ассистента, не для продакшн-обзвона.
    """
    if not CONFIG.PLATFORM_CALLER_ID:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Тестовые звонки не настроены")

    _reject_blocked_destination(
        request.called_number,
        country_detail=f"Звонки доступны только на номера с {allowed_country_codes_phrase()}",
        premium_detail="Звонки на этот номер не поддерживаются",
        log_event="test_call_destination_blocked",
    )

    allowed, billing_reason = await can_workspace_make_calls(call_service.db, ws.workspace_id)
    if not allowed:
        raise HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED, detail=billing_reason)

    assistant_config = await call_service.load_assistant_config(request.assistant_id, ws.workspace_id)
    if not assistant_config:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Ассистент {request.assistant_id} не найден")

    try:
        admission = await call_service.create_outbound_call(
            called_number=request.called_number,
            outgoing_number=CONFIG.PLATFORM_CALLER_ID,
            assistant_id=request.assistant_id,
            assistant_config=assistant_config,
            phone_number_id=None,
        )
        call = admission.call

        await enqueue_call_or_discard(call_service.db, call)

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
            detail="Не удалось поставить тестовый звонок в очередь. Попробуйте снова",
        ) from e


@router.post("/demo", include_in_schema=False)
async def queue_demo_call(
    request_body: DemoCallRequest,
    request: Request,
    _: InternalOnly,
    call_service: CallSvc,
) -> DemoCallResponse:
    if reason := looks_like_bot(request_body):
        logger.warning(f"demo_call_dropped reason={reason}")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Демо-звонки временно недоступны")

    _reject_blocked_destination(
        request_body.phone_number,
        country_detail=f"Демо доступно только для номеров с {allowed_country_codes_phrase()}",
        premium_detail="Этот номер не поддерживается для демо",
        log_event="demo_call_destination_blocked",
    )

    if not CONFIG.PLATFORM_CALLER_ID:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Демо-звонки не настроены")

    demo_info: DemoAssistantInfo | None = getattr(request.app.state, "demo_assistant", None)
    if not demo_info:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Демо-ассистент не настроен")

    if quota := await demo_quota_exceeded(call_service.db, demo_info.workspace_id, request_body.phone_number):
        logger.warning(f"Demo call refused: {quota} for this number")
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="На сегодня лимит демо-звонков на этот номер исчерпан. Зарегистрируйтесь — или попробуйте завтра",
        )

    assistant_config = await call_service.load_assistant_config(demo_info.assistant_id, demo_info.workspace_id)
    if not assistant_config:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Демо-ассистент не найден")

    assistant_config.system_prompt += (
        f"\n\n## Идентичность\n\nТвоё имя — **{DEMO_ASSISTANT_NAME}**. "
        "Всегда представляйся этим именем, когда спрашивают, кто ты."
    )
    addendum = get_demo_context_addendum(request_body.context)
    if addendum:
        assistant_config.system_prompt += "\n\n" + addendum
    try:
        admission = await call_service.create_outbound_call(
            called_number=request_body.phone_number,
            outgoing_number=CONFIG.PLATFORM_CALLER_ID,
            assistant_id=demo_info.assistant_id,
            assistant_config=assistant_config,
            phone_number_id=None,
        )
        call = admission.call

        await enqueue_call_or_discard(call_service.db, call)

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
            detail="Не удалось инициировать демо-звонок. Попробуйте снова",
        ) from e


@router.get("/{call_id}/status")
async def get_call_status(call_id: UUID, ws: WorkspaceViewer, call_service: CallSvc) -> CallStatusResponse:
    """
    Возвращает минимальный статус звонка: текущее состояние, длительность,
    причину завершения. Облегчённая версия — подходит для опроса в ожидании
    завершения.
    """
    call = await call_service.get_call_for_workspace(call_id, ws.workspace_id)

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")

    return call


@router.get("/{call_id}/recording")
async def get_call_recording(call_id: UUID, ws: WorkspaceViewer, call_service: CallSvc) -> RecordingResponse:
    """
    Возвращает подписанный URL для скачивания аудиозаписи звонка. Ссылка
    действует ограниченное время; для звонков без сохранённой записи
    возвращается ошибка «не найдено». Запись стереофоническая: в левом канале
    собеседник, в правом — ассистент, а после перевода и сотрудник.
    """
    call = await call_service.get_call_for_workspace(call_id, ws.workspace_id)

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")

    if not call.recording_key:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Для этого звонка нет записи")

    url = await get_file_url(call.recording_key)
    if not url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Файл записи не найден в хранилище")

    return RecordingResponse(url=url)


@router.get("/{call_id}")
async def get_call(call_id: UUID, ws: WorkspaceViewer, call_service: CallSvc) -> CallResponse:
    """Возвращает полную информацию о звонке: метаданные, расшифровка, результаты ИИ-анализа, ссылка на запись."""
    call = await call_service.get_call_for_workspace(call_id, ws.workspace_id)

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")

    return call


@router.post("/{call_id}/hangup")
async def hangup_call(call_id: UUID, ws: WorkspaceMember, call_service: CallSvc) -> HangupResponse:
    """Завершает активный (идущий) звонок. Звонки, которые ещё не начались, отменяются через отдельный эндпоинт."""
    call = await call_service.get_call_for_workspace(call_id, ws.workspace_id)

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")

    if call.status != CallStatusEnum.PROCESSING:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Звонок не в процессе")

    if not call.call_sid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Идентификатор звонка недоступен для завершения"
        )

    return await call_service.hangup_call(call)


@router.post("/{call_id}/cancel")
async def cancel_call(call_id: UUID, ws: WorkspaceMember, call_service: CallSvc) -> CallResponse:
    """Отменяет запланированный или ожидающий звонок. Активные (идущие) звонки завершаются через отдельный эндпоинт."""
    call = await call_service.get_call_for_workspace(call_id, ws.workspace_id)

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")

    cancellable_statuses = {CallStatusEnum.SCHEDULED, CallStatusEnum.QUEUED}
    if call.status not in cancellable_statuses:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Звонок в текущем статусе нельзя отменить. Отменить можно только запланированный или ожидающий "
            "звонок",
        )

    current = await call_service.cancel_call(call)
    if current.status != CallStatusEnum.CANCELLED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Статус звонка изменился. Обновите страницу")
    return current


@router.get("/{call_id}/whisper")
async def get_call_whisper_availability(
    call_id: UUID,
    ws: WorkspaceAdmin,
    call_service: CallSvc,
) -> LiveWhisperAvailabilityResponse:
    """Проверяет, может ли обслуживающий звонок ассистент принять подсказку"""
    call = await call_service.get_call_for_workspace(call_id, ws.workspace_id)
    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")
    available = call.status == CallStatusEnum.PROCESSING and await get_whisper_availability(call_id, ws.workspace_id)
    return LiveWhisperAvailabilityResponse(available=available)


@router.post("/{call_id}/whisper")
async def send_whisper(
    call_id: UUID,
    body: LiveWhisperRequest,
    ws: WorkspaceAdmin,
    call_service: CallSvc,
) -> LiveWhisperResponse:
    """
    Отправляет подсказку («whisper») ассистенту во время активного звонка —
    попадает в контекст модели, но не озвучивается клиенту. Доступно только
    пока звонок идёт.
    """
    call = await call_service.get_call_for_workspace(call_id, ws.workspace_id)

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")

    if call.status != CallStatusEnum.PROCESSING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Подсказка доступна только для активных звонков",
        )

    return await publish_whisper(call_id, ws.workspace_id, body)
