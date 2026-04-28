from uuid import UUID

from fastapi import APIRouter, File, HTTPException, UploadFile, status

from src.dependencies import KnowledgeSvc, WorkspaceAdmin, WorkspaceUser
from src.enums.knowledge import KnowledgeSourceTypeEnum, KnowledgeSyncStatusEnum
from src.infrastructure.storage import get_file_url
from src.schemas.knowledge import (
    KnowledgeDocumentDownloadResponse,
    KnowledgeDocumentListResponse,
    KnowledgeDocumentResponse,
    KnowledgeSyncRequest,
    KnowledgeSyncResponse,
)
from src.services.knowledge import MAX_FILE_SIZE, SUPPORTED_MIMES, KnowledgeService
from src.taskiq.tasks.knowledge import sync_knowledge_workspace_task
from src.utils.file_signatures import verify_signature

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


@router.get("")
async def list_documents(
    user: WorkspaceUser,
    service: KnowledgeSvc,
    page: int = 1,
    page_size: int = 50,
    source_type: KnowledgeSourceTypeEnum | None = None,
) -> KnowledgeDocumentListResponse:
    """Возвращает постраничный список документов базы знаний с опциональным фильтром по типу источника."""
    items, total = await service.list_documents(user.workspace_id, page, page_size, source_type=source_type)
    return KnowledgeDocumentListResponse(items=items, total=total, page=page, page_size=page_size)


@router.post("", status_code=status.HTTP_201_CREATED)
async def upload_document(
    user: WorkspaceAdmin,
    service: KnowledgeSvc,
    file: UploadFile = File(...),
) -> KnowledgeDocumentResponse:
    """
    Загружает документ в базу знаний. Индексация запускается асинхронно —
    документ сразу доступен в списке, но станет находимым в ответах
    ассистента после фоновой обработки.
    """
    content_type = service.resolve_content_type(file.content_type, file.filename)
    if content_type is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Неподдерживаемый тип файла. Разрешены: {', '.join(sorted(SUPPORTED_MIMES))}",
        )

    file_data = await file.read()
    if len(file_data) > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Файл слишком большой. Максимум: {MAX_FILE_SIZE // 1024 // 1024} МБ",
        )

    if len(file_data) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Файл пуст",
        )

    # Magic-byte check for binary formats (PDF, DOCX). Text/markdown
    # always pass — no reliable signature — so ``verify_signature``
    # returns True for them and the downstream text pipeline handles
    # sanitisation.
    if not verify_signature(content_type, file_data):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Содержимое файла не соответствует заявленному типу.",
        )

    doc = await service.upload_document(
        workspace_id=user.workspace_id,
        filename=file.filename or "document",
        content_type=content_type,
        file_data=file_data,
    )

    # Invalidate knowledge cache so new calls see the updated documents.
    await KnowledgeService.invalidate_cache(user.workspace_id)

    return doc


@router.post("/sync", status_code=status.HTTP_202_ACCEPTED)
async def sync_knowledge(
    payload: KnowledgeSyncRequest,
    user: WorkspaceAdmin,
) -> KnowledgeSyncResponse:
    """
    Асинхронно переиндексирует базу знаний рабочего пространства. Возвращает
    управление сразу; о завершении узнавайте через live-поток или повторный
    опрос.
    """
    await sync_knowledge_workspace_task.kiq(str(user.workspace_id), payload.reason.value)
    return KnowledgeSyncResponse(status=KnowledgeSyncStatusEnum.QUEUED, reason=payload.reason)


@router.get("/{document_id}")
async def get_document(
    document_id: UUID,
    user: WorkspaceUser,
    service: KnowledgeSvc,
) -> KnowledgeDocumentResponse:
    """Возвращает метаданные документа (имя, размер, тип, статус индексации)."""
    doc = await service.get_document_by_id(document_id, user.workspace_id)
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Документ не найден")
    return doc


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: UUID,
    user: WorkspaceAdmin,
    service: KnowledgeSvc,
):
    """Удаляет документ и все его индексные записи. Ассистенты перестают использовать его в ответах сразу."""
    deleted = await service.delete_document(document_id, user.workspace_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Документ не найден")

    # Invalidate knowledge cache so new calls see the updated state.
    await KnowledgeService.invalidate_cache(user.workspace_id)


@router.get("/{document_id}/download")
async def download_document(
    document_id: UUID,
    user: WorkspaceUser,
    service: KnowledgeSvc,
) -> KnowledgeDocumentDownloadResponse:
    """Возвращает подписанный URL для скачивания исходного файла документа. Ссылка имеет ограниченный срок действия."""
    doc = await service.get_document_by_id(document_id, user.workspace_id)
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Документ не найден")
    # TTL governed by ``PRESIGNED_URL_TTL_SECONDS`` in ``infrastructure/storage.py``.
    url = await get_file_url(doc.storage_key)
    return KnowledgeDocumentDownloadResponse(url=url)
