from uuid import UUID

from fastapi import APIRouter, HTTPException, status

from src.dependencies import WebhookSvc, WorkspaceAdmin, WorkspaceViewer
from src.enums.webhook import WebhookEventTypeEnum
from src.schemas.webhook import (
    WebhookDeliveryListResponse,
    WebhookEndpointCreatedResponse,
    WebhookEndpointCreateRequest,
    WebhookEndpointEventsRequest,
    WebhookEndpointListResponse,
    WebhookEndpointResponse,
    WebhookEndpointStatusRequest,
    WebhookEventCatalogResponse,
)
from src.utils.ssrf import UnsafeUrlError

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

DELIVERY_PAGE = 50


@router.get("/events")
async def list_webhook_event_types(ws: WorkspaceViewer) -> WebhookEventCatalogResponse:
    """Список событий, на которые можно подписаться."""
    return WebhookEventCatalogResponse(items=list(WebhookEventTypeEnum))


@router.get("/endpoints")
async def list_webhook_endpoints(ws: WorkspaceViewer, service: WebhookSvc) -> WebhookEndpointListResponse:
    """Возвращает подключённые вебхуки рабочего пространства. Секреты не возвращаются."""
    return WebhookEndpointListResponse(items=await service.list_endpoints(ws.workspace_id))


@router.post("/endpoints", status_code=status.HTTP_201_CREATED)
async def create_webhook_endpoint(
    payload: WebhookEndpointCreateRequest,
    ws: WorkspaceAdmin,
    service: WebhookSvc,
) -> WebhookEndpointCreatedResponse:
    """Подключает вебхук. Секрет подписи (Standard Webhooks, `whsec_…`) возвращается один раз — сохраните его.

    Доставка «минимум один раз»: дедуплицируйте по `id` события. Порядок не гарантируется — сверяйтесь с
    временными метками в payload. Подпись: заголовок `webhook-signature` по Standard Webhooks v1.

    `event_types` ограничивает подписку выбранными событиями; если его не передать, приходят все события,
    включая те, что появятся позже.
    """
    try:
        created = await service.create_endpoint(
            ws.workspace_id,
            payload.url,
            payload.description,
            payload.event_types,
        )
    except UnsafeUrlError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Укажите публичный HTTPS-адрес вебхука",
        ) from exc
    if created is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Такой вебхук уже подключён")
    endpoint, secret = created
    return WebhookEndpointCreatedResponse(endpoint=endpoint, secret=secret)


@router.patch("/endpoints/{endpoint_id}")
async def set_webhook_endpoint_status(
    endpoint_id: UUID,
    payload: WebhookEndpointStatusRequest,
    ws: WorkspaceAdmin,
    service: WebhookSvc,
) -> WebhookEndpointResponse:
    """Включает или отключает вебхук. Включение сбрасывает счётчик неудачных доставок."""
    endpoint = await service.set_status(ws.workspace_id, endpoint_id, payload.status)
    if endpoint is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Вебхук не найден")
    return endpoint


@router.patch("/endpoints/{endpoint_id}/events")
async def set_webhook_endpoint_events(
    endpoint_id: UUID,
    payload: WebhookEndpointEventsRequest,
    ws: WorkspaceAdmin,
    service: WebhookSvc,
) -> WebhookEndpointResponse:
    """Меняет подписку на события. Без `event_types` вебхук снова получает все события."""
    endpoint = await service.set_event_types(ws.workspace_id, endpoint_id, payload.event_types)
    if endpoint is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Вебхук не найден")
    return endpoint


@router.post("/endpoints/{endpoint_id}/secret")
async def rotate_webhook_secret(
    endpoint_id: UUID,
    ws: WorkspaceAdmin,
    service: WebhookSvc,
) -> WebhookEndpointCreatedResponse:
    """Выдаёт новый секрет подписи. Прежний продолжает подписывать ещё сутки — обновите приёмник без простоя."""
    rotated = await service.rotate_secret(ws.workspace_id, endpoint_id)
    if rotated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Вебхук не найден")
    endpoint, secret = rotated
    return WebhookEndpointCreatedResponse(endpoint=endpoint, secret=secret)


@router.delete("/endpoints/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_webhook_endpoint(endpoint_id: UUID, ws: WorkspaceAdmin, service: WebhookSvc) -> None:
    """Удаляет вебхук. События перестанут отправляться на этот адрес."""
    if not await service.delete_endpoint(ws.workspace_id, endpoint_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Вебхук не найден")


@router.get("/endpoints/{endpoint_id}/deliveries")
async def list_webhook_deliveries(
    endpoint_id: UUID,
    ws: WorkspaceViewer,
    service: WebhookSvc,
) -> WebhookDeliveryListResponse:
    """Журнал доставок вебхука: код ответа, число попыток и когда будет следующая."""
    if await service.get_endpoint(ws.workspace_id, endpoint_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Вебхук не найден")
    return WebhookDeliveryListResponse(items=await service.list_deliveries(ws.workspace_id, endpoint_id, DELIVERY_PAGE))
