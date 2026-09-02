from uuid import UUID

from fastapi import APIRouter, File, HTTPException, UploadFile, status

from src.dependencies import AssistantSvc, KnowledgeSvc, WorkspaceAdmin, WorkspaceMember
from src.enums.knowledge import KnowledgeSyncStatusEnum
from src.infrastructure.storage import get_file_url
from src.schemas.knowledge import (
    KnowledgeDocumentDownloadResponse,
    KnowledgeDocumentListResponse,
    KnowledgeDocumentResponse,
    KnowledgeSyncRequest,
    KnowledgeSyncResponse,
)
from src.services.knowledge import MAX_FILE_SIZE, SUPPORTED_MIMES, KnowledgeDeletionError
from src.taskiq.tasks.knowledge import process_knowledge_document_task, sync_knowledge_assistant_task
from src.utils.uploads import read_validated_upload

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


@router.get("")
async def list_documents(
    ws: WorkspaceMember,
    service: KnowledgeSvc,
    page: int = 1,
    page_size: int = 50,
) -> KnowledgeDocumentListResponse:
    """Возвращает постраничный список документов базы знаний."""
    items, total = await service.list_documents(ws.workspace_id, page, page_size)
    return KnowledgeDocumentListResponse(items=items, total=total, page=page, page_size=page_size)


@router.post("", status_code=status.HTTP_201_CREATED)
async def upload_document(
    ws: WorkspaceAdmin,
    service: KnowledgeSvc,
    file: UploadFile = File(...),
) -> KnowledgeDocumentResponse:
    """
    Загружает документ в базу знаний. Индексация запускается асинхронно —
    документ сразу доступен в списке, но станет находимым в ответах
    ассистента после фоновой обработки.
    """
    file_data, content_type = await read_validated_upload(file, allowed=SUPPORTED_MIMES, max_size=MAX_FILE_SIZE)

    doc = await service.upload_document(
        workspace_id=ws.workspace_id,
        filename=file.filename or "document",
        content_type=content_type,
        file_data=file_data,
    )
    await process_knowledge_document_task.kiq(str(doc.id), str(ws.workspace_id))
    return doc


@router.post("/sync", status_code=status.HTTP_202_ACCEPTED)
async def sync_knowledge(
    payload: KnowledgeSyncRequest,
    ws: WorkspaceAdmin,
    assistant_service: AssistantSvc,
) -> KnowledgeSyncResponse:
    """Асинхронно переиндексирует базы знаний всех ассистентов. Возвращает управление сразу; о завершении узнавайте опросом статуса документа."""
    assistant_ids = await assistant_service.list_assistant_ids_for_workspace(ws.workspace_id)
    for assistant_id in assistant_ids:
        await sync_knowledge_assistant_task.kiq(str(assistant_id), payload.reason.value)
    return KnowledgeSyncResponse(status=KnowledgeSyncStatusEnum.QUEUED, reason=payload.reason)


@router.get("/{document_id}")
async def get_document(document_id: UUID, ws: WorkspaceMember, service: KnowledgeSvc) -> KnowledgeDocumentResponse:
    """Возвращает метаданные документа (имя, размер, тип, статус индексации)."""
    doc = await service.get_document_by_id(document_id, ws.workspace_id)
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Документ не найден")
    return doc


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: UUID, ws: WorkspaceAdmin, service: KnowledgeSvc) -> None:
    """Удаляет документ и все его индексные записи. Ассистенты перестают использовать его в ответах сразу."""
    try:
        deleted = await service.delete_document(document_id, ws.workspace_id)
    except KnowledgeDeletionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Не удалось полностью удалить документ. Повторите попытку",
        ) from exc
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Документ не найден")


@router.get("/{document_id}/download")
async def download_document(
    document_id: UUID,
    ws: WorkspaceMember,
    service: KnowledgeSvc,
) -> KnowledgeDocumentDownloadResponse:
    """Возвращает подписанный URL для скачивания исходного файла документа. Ссылка имеет ограниченный срок действия."""
    doc = await service.get_document_by_id(document_id, ws.workspace_id)
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Документ не найден")
    url = await get_file_url(doc.storage_key)
    if url is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Файл недоступен в хранилище")
    return KnowledgeDocumentDownloadResponse(url=url)
