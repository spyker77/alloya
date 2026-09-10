import asyncio
import logging
from math import ceil
from uuid import UUID

from fastapi import APIRouter, File, HTTPException, Query, UploadFile, status

from src.dependencies import AssistantSvc, CallSvc, WorkspaceAdmin, WorkspaceMember, WorkspaceViewer
from src.enums.assistant import AssistantGuidelineStatusEnum
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.infrastructure.rate_limiter import RateLimiter
from src.infrastructure.storage import get_file_url
from src.models.assistant import Assistant
from src.schemas.assistant import (
    AssistantCapabilities,
    AssistantConfigurationError,
    AssistantCreate,
    AssistantGuidelineListResponse,
    AssistantGuidelineResponse,
    AssistantGuidelineStatusUpdate,
    AssistantLeaderboardResponse,
    AssistantListResponse,
    AssistantResponse,
    AssistantUpdate,
)
from src.schemas.call import CallListResponse
from src.services.assistant import MAX_AVATAR_SIZE, SUPPORTED_AVATAR_MIMES
from src.utils.file_signatures import verify_signature

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/assistants", tags=["assistants"])


async def _build_response(assistant: Assistant) -> AssistantResponse:
    response = AssistantResponse.model_validate(assistant)
    if assistant.avatar_url:
        response.avatar_url = await get_file_url(assistant.avatar_url)
    return response


async def _build_responses(assistants: list[Assistant]) -> list[AssistantResponse]:
    return list(await asyncio.gather(*(_build_response(a) for a in assistants)))


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_assistant(
    data: AssistantCreate,
    ws: WorkspaceMember,
    assistant_service: AssistantSvc,
) -> AssistantResponse:
    """Создаёт нового ассистента в рабочем пространстве. Имя должно быть уникальным в пределах рабочего пространства."""
    if await assistant_service.check_name_exists(data.name, ws.workspace_id, exclude_assistant_id=None):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Ассистент с именем «{data.name}» уже существует",
        )

    assistant = await assistant_service.create_assistant(data, ws.workspace_id)
    return await _build_response(assistant)


@router.get("")
async def list_assistants(
    ws: WorkspaceViewer,
    assistant_service: AssistantSvc,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None, max_length=100),
    voice: str | None = Query(None),
) -> AssistantListResponse:
    """Возвращает постраничный список ассистентов с опциональным поиском по имени и фильтрами по голосу и языку."""
    assistants, total = await assistant_service.list_assistants(
        ws.workspace_id,
        page,
        page_size,
        search=search,
        voice=voice,
    )
    return AssistantListResponse(
        items=await _build_responses(assistants),
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/leaderboard")
async def get_assistant_leaderboard(
    ws: WorkspaceViewer,
    assistant_service: AssistantSvc,
    days: int = Query(0, ge=0, le=3650, description="Период в днях (0 — за всё время)"),
) -> AssistantLeaderboardResponse:
    """Ранжирует ассистентов по показателям звонков за указанный период (`days=0` — за всё время)."""
    return await assistant_service.get_leaderboard(ws.workspace_id, days)


@router.get("/{assistant_id}")
async def get_assistant(assistant_id: UUID, ws: WorkspaceViewer, assistant_service: AssistantSvc) -> AssistantResponse:
    """Возвращает конфигурацию ассистента и подписанный URL его аватара."""
    assistant = await assistant_service.get_assistant_by_id(assistant_id, ws.workspace_id)
    if not assistant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ассистент не найден")
    return await _build_response(assistant)


@router.get("/{assistant_id}/capabilities")
async def get_assistant_capabilities(
    assistant_id: UUID,
    ws: WorkspaceViewer,
    call_service: CallSvc,
) -> AssistantCapabilities:
    """Проверяет доступные действия сохранённого ассистента и сообщает об ограничениях подключений."""
    config = await call_service.load_assistant_config(assistant_id, ws.workspace_id)
    if config is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ассистент не найден")
    await call_service.db.commit()
    allowed, retry_after = await RateLimiter.acquire(f"capabilities:{ws.workspace_id}", rate=1 / 15, capacity=3)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Проверка уже выполнялась недавно — попробуйте чуть позже",
            headers={"Retry-After": str(max(1, ceil(retry_after)))},
        )
    dispatcher = ToolDispatcher(
        ctx=ToolContext(
            assistant_config=config,
            assistant_id=assistant_id,
            session_id=f"capabilities-{assistant_id}",
            caller_direction=None,
            caller_phone=None,
            test_mode=False,
        ),
        transcript=[],
    )
    await dispatcher.build_tools()
    return dispatcher.capabilities()


@router.get("/{assistant_id}/calls")
async def list_assistant_calls(
    assistant_id: UUID,
    ws: WorkspaceViewer,
    assistant_service: AssistantSvc,
    call_service: CallSvc,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
) -> CallListResponse:
    """Возвращает постраничный список звонков, которые обрабатывал указанный ассистент."""
    assistant = await assistant_service.get_assistant_by_id(assistant_id, ws.workspace_id)
    if not assistant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ассистент не найден")

    calls, total = await call_service.list_calls_for_assistant(ws.workspace_id, assistant_id, page, page_size)
    return CallListResponse(items=calls, total=total, page=page, page_size=page_size)


@router.get("/{assistant_id}/guidelines")
async def list_assistant_guidelines(
    assistant_id: UUID,
    ws: WorkspaceViewer,
    assistant_service: AssistantSvc,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    guideline_status: AssistantGuidelineStatusEnum | None = Query(None, alias="status"),
) -> AssistantGuidelineListResponse:
    """Возвращает журнал правил, которые самообучение добавило к поведению ассистента."""
    if not await assistant_service.exists_in_workspace(assistant_id, ws.workspace_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ассистент не найден")
    guidelines, total = await assistant_service.list_guidelines(
        assistant_id,
        ws.workspace_id,
        page,
        page_size,
        guideline_status,
    )
    counts = await assistant_service.count_guidelines_by_status(assistant_id, ws.workspace_id)
    return AssistantGuidelineListResponse(
        items=[
            AssistantGuidelineResponse(
                id=guideline.id,
                guideline=guideline.guideline,
                reason=guideline.reason,
                excerpt_turns=guideline.excerpt_turns,
                status=guideline.status,
                source_call_id=guideline.source_call_id,
                created_at=guideline.created_at,
                updated_at=guideline.updated_at,
            )
            for guideline in guidelines
        ],
        total=total,
        page=page,
        page_size=page_size,
        counts=counts,
    )


@router.patch("/{assistant_id}/guidelines/{guideline_id}")
async def update_assistant_guideline(
    assistant_id: UUID,
    guideline_id: UUID,
    data: AssistantGuidelineStatusUpdate,
    ws: WorkspaceMember,
    assistant_service: AssistantSvc,
) -> AssistantGuidelineResponse:
    """Отменяет правило самообучения или возвращает его в работу; инструкции ассистента пересобираются сразу."""
    if not await assistant_service.exists_in_workspace(assistant_id, ws.workspace_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ассистент не найден")
    guideline = await assistant_service.set_guideline_status(
        assistant_id,
        guideline_id,
        ws.workspace_id,
        data.status,
    )
    if guideline is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Правило не найдено")
    return guideline


@router.patch("/{assistant_id}")
async def update_assistant(
    assistant_id: UUID,
    data: AssistantUpdate,
    ws: WorkspaceMember,
    assistant_service: AssistantSvc,
) -> AssistantResponse:
    """Частично обновляет настройки ассистента. Передайте только изменяемые поля; остальные сохранят прежние значения."""
    if data.name:
        existing_assistant = await assistant_service.get_assistant_by_id(assistant_id, ws.workspace_id)
        if not existing_assistant:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ассистент не найден")

        if data.name != existing_assistant.name and await assistant_service.check_name_exists(
            data.name,
            ws.workspace_id,
            exclude_assistant_id=assistant_id,
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=f"Ассистент с именем «{data.name}» уже существует"
            )

    try:
        assistant = await assistant_service.update_assistant(assistant_id, data, ws.workspace_id)
    except AssistantConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.detail,
        ) from exc
    if not assistant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ассистент не найден")
    return await _build_response(assistant)


@router.post("/{assistant_id}/clone", status_code=status.HTTP_201_CREATED)
async def clone_assistant(
    assistant_id: UUID,
    ws: WorkspaceMember,
    assistant_service: AssistantSvc,
) -> AssistantResponse:
    """Создаёт копию ассистента с основными настройками. Аватар не копируется."""
    assistant = await assistant_service.clone_assistant(assistant_id, ws.workspace_id)
    if not assistant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ассистент не найден")
    return await _build_response(assistant)


@router.post("/{assistant_id}/avatar")
async def upload_avatar(
    assistant_id: UUID,
    ws: WorkspaceMember,
    assistant_service: AssistantSvc,
    file: UploadFile = File(...),
) -> AssistantResponse:
    """Загружает аватар ассистента. Принимаются изображения PNG, JPEG и WebP до 2 МБ."""
    content_type = file.content_type
    if content_type not in SUPPORTED_AVATAR_MIMES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Неподдерживаемый тип аватара. Разрешены: {', '.join(sorted(SUPPORTED_AVATAR_MIMES))}",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Файл пуст")
    if len(data) > MAX_AVATAR_SIZE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Аватар слишком большой. Максимум: {MAX_AVATAR_SIZE // 1024 // 1024} МБ",
        )
    if not verify_signature(content_type, data):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Недействительное изображение: содержимое файла не соответствует заявленному типу",
        )

    try:
        assistant = await assistant_service.set_avatar(assistant_id, ws.workspace_id, data, content_type)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Загруженный файл не является валидным изображением",
        ) from e
    if not assistant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ассистент не найден")
    return await _build_response(assistant)


@router.delete("/{assistant_id}/avatar")
async def delete_avatar(
    assistant_id: UUID,
    ws: WorkspaceMember,
    assistant_service: AssistantSvc,
) -> AssistantResponse:
    """Удаляет аватар ассистента — вместо него будет отображаться автоматический аватар по умолчанию."""
    assistant = await assistant_service.remove_avatar(assistant_id, ws.workspace_id)
    if not assistant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ассистент не найден")
    return await _build_response(assistant)


@router.delete("/{assistant_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_assistant(assistant_id: UUID, ws: WorkspaceAdmin, assistant_service: AssistantSvc) -> None:
    """Удаляет ассистента. Связанные номера автоматически отвязываются; исторические звонки сохраняются."""
    deleted = await assistant_service.delete_assistant(assistant_id, ws.workspace_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ассистент не найден")
