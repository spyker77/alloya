from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status

from src.dependencies import WebsiteKnowledgeSvc, WorkspaceAdmin, WorkspaceUser
from src.enums.knowledge import KnowledgeDocumentStatusEnum, WebsiteSourceStatusEnum
from src.schemas.website_knowledge import (
    LinkAssistantRequest,
    LinkAssistantResponse,
    WebsitePageDetailResponse,
    WebsitePageListResponse,
    WebsitePageResponse,
    WebsitePageUpdate,
    WebsiteSourceCreate,
    WebsiteSourceListResponse,
    WebsiteSourceResponse,
    WebsiteSourceUpdate,
)
from src.taskiq.tasks.website import crawl_website_task, refresh_website_page_task

router = APIRouter(prefix="/knowledge/websites", tags=["knowledge-websites"])


@router.get("")
async def list_sources(
    user: WorkspaceUser,
    service: WebsiteKnowledgeSvc,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
) -> WebsiteSourceListResponse:
    """Возвращает постраничный список источников-сайтов со статусами обхода."""
    items, total = await service.list_sources(user.workspace_id, page, page_size)
    return WebsiteSourceListResponse(items=items, total=total, page=page, page_size=page_size)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_source(
    payload: WebsiteSourceCreate,
    user: WorkspaceAdmin,
    service: WebsiteKnowledgeSvc,
) -> WebsiteSourceResponse:
    """
    Добавляет сайт как источник знаний и запускает первый обход асинхронно.
    Дождитесь завершения обхода перед использованием источника в звонках.
    """
    source = await service.create_source(payload, workspace_id=user.workspace_id)
    await crawl_website_task.kiq(str(source.id))
    return source


@router.get("/linked-to-assistant/{assistant_id}")
async def get_linked_sources(
    assistant_id: UUID,
    user: WorkspaceUser,
    service: WebsiteKnowledgeSvc,
) -> list[str]:
    """Возвращает идентификаторы источников-сайтов, привязанных к указанному ассистенту."""
    return await service.get_linked_source_ids(assistant_id, user.workspace_id)


@router.get("/{source_id}")
async def get_source(
    source_id: UUID,
    user: WorkspaceUser,
    service: WebsiteKnowledgeSvc,
) -> WebsiteSourceResponse:
    """Возвращает метаданные источника-сайта: URL, статус обхода, количество страниц, дата последнего обновления."""
    source = await service.get_source(source_id, user.workspace_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Источник (сайт) не найден")
    return source


@router.patch("/{source_id}")
async def update_source(
    source_id: UUID,
    payload: WebsiteSourceUpdate,
    user: WorkspaceAdmin,
    service: WebsiteKnowledgeSvc,
) -> WebsiteSourceResponse:
    """Обновляет параметры обхода (глубина, доменные ограничения, включённые/исключённые паттерны URL)."""
    source = await service.get_source(source_id, user.workspace_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Источник (сайт) не найден")
    return await service.update_source(source, payload)


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_source(
    source_id: UUID,
    user: WorkspaceAdmin,
    service: WebsiteKnowledgeSvc,
):
    """Удаляет источник-сайт вместе со всеми проиндексированными страницами и отвязывает его от ассистентов."""
    source = await service.get_source(source_id, user.workspace_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Источник (сайт) не найден")
    await service.delete_source(source)


@router.post("/{source_id}/crawl", status_code=status.HTTP_202_ACCEPTED)
async def trigger_crawl(
    source_id: UUID,
    user: WorkspaceAdmin,
    service: WebsiteKnowledgeSvc,
) -> WebsiteSourceResponse:
    """
    Запускает обход сайта и индексацию страниц в базу знаний. Обход
    асинхронный; дождитесь завершения перед использованием источника.
    Повторный запуск во время активного обхода отклоняется.
    """
    source = await service.get_source(source_id, user.workspace_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Источник (сайт) не найден")
    if source.status == WebsiteSourceStatusEnum.CRAWLING:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Обход сайта уже выполняется")

    await crawl_website_task.kiq(str(source.id))
    return source


@router.post("/{source_id}/link-assistant")
async def link_assistant(
    source_id: UUID,
    payload: LinkAssistantRequest,
    user: WorkspaceAdmin,
    service: WebsiteKnowledgeSvc,
) -> LinkAssistantResponse:
    """Привязывает все страницы источника к указанному ассистенту — они становятся частью его базы знаний."""
    source = await service.get_source(source_id, user.workspace_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Источник (сайт) не найден")

    linked = await service.link_all_pages_to_assistant(source.id, payload.assistant_id)
    return LinkAssistantResponse(linked=linked)


@router.post("/{source_id}/unlink-assistant")
async def unlink_assistant(
    source_id: UUID,
    payload: LinkAssistantRequest,
    user: WorkspaceAdmin,
    service: WebsiteKnowledgeSvc,
) -> LinkAssistantResponse:
    """Отвязывает все страницы источника от ассистента. Сами страницы и индекс сохраняются."""
    source = await service.get_source(source_id, user.workspace_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Источник (сайт) не найден")

    unlinked = await service.unlink_all_pages_from_assistant(source.id, payload.assistant_id)
    return LinkAssistantResponse(linked=unlinked)


@router.get("/{source_id}/pages")
async def list_pages(
    source_id: UUID,
    user: WorkspaceUser,
    service: WebsiteKnowledgeSvc,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
) -> WebsitePageListResponse:
    """Возвращает постраничный список страниц источника: URL, заголовок, статус индексации."""
    source = await service.get_source(source_id, user.workspace_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Источник (сайт) не найден")

    items, total = await service.list_pages(source.id, page, page_size)
    return WebsitePageListResponse(items=items, total=total, page=page, page_size=page_size)


@router.get("/{source_id}/pages/{page_id}")
async def get_page(
    source_id: UUID,
    page_id: UUID,
    user: WorkspaceUser,
    service: WebsiteKnowledgeSvc,
) -> WebsitePageDetailResponse:
    """Возвращает страницу вместе с её текстовым содержимым, используемым для RAG."""
    source = await service.get_source(source_id, user.workspace_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Источник (сайт) не найден")

    page = await service.get_page(page_id, source.id)
    if not page:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Страница не найдена")

    content = await service.get_page_content(page)
    response = WebsitePageDetailResponse.model_validate(page)
    response.content = content
    return response


@router.patch("/{source_id}/pages/{page_id}")
async def update_page(
    source_id: UUID,
    page_id: UUID,
    payload: WebsitePageUpdate,
    user: WorkspaceAdmin,
    service: WebsiteKnowledgeSvc,
) -> WebsitePageDetailResponse:
    """
    Редактирует текстовое содержимое страницы вручную. Следующий полный обход
    сайта перезапишет правки; используйте для быстрой корректировки между
    обходами.
    """
    source = await service.get_source(source_id, user.workspace_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Источник (сайт) не найден")

    page = await service.get_page(page_id, source.id)
    if not page:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Страница не найдена")

    updated = await service.update_page(page, payload, workspace_id=user.workspace_id)

    content = await service.get_page_content(updated)
    response = WebsitePageDetailResponse.model_validate(updated)
    response.content = content
    return response


@router.post("/{source_id}/pages/{page_id}/refresh", status_code=status.HTTP_202_ACCEPTED)
async def refresh_page(
    source_id: UUID,
    page_id: UUID,
    user: WorkspaceAdmin,
    service: WebsiteKnowledgeSvc,
) -> WebsitePageResponse:
    """Асинхронно перезагружает одну страницу и переиндексирует её. Повторный вызов во время обработки отклоняется."""
    source = await service.get_source(source_id, user.workspace_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Источник (сайт) не найден")

    page = await service.get_page(page_id, source.id)
    if not page:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Страница не найдена")

    if page.status == KnowledgeDocumentStatusEnum.PROCESSING:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Страница уже обрабатывается")

    await refresh_website_page_task.kiq(str(page.id), str(user.workspace_id))
    return page


@router.delete("/{source_id}/pages/{page_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_page(
    source_id: UUID,
    page_id: UUID,
    user: WorkspaceAdmin,
    service: WebsiteKnowledgeSvc,
):
    """Удаляет одну страницу из источника — её индекс вычищается, остальные страницы не затрагиваются."""
    source = await service.get_source(source_id, user.workspace_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Источник (сайт) не найден")

    page = await service.get_page(page_id, source.id)
    if not page:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Страница не найдена")

    await service.delete_page(page, user.workspace_id)
