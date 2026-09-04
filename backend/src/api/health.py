from fastapi import APIRouter, Request, Response, status

from src.config import CONFIG
from src.dependencies import HealthSvc
from src.enums.common import HealthStatusEnum
from src.handlers.drain_token import presents_drain_token
from src.schemas.health import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def liveness_check() -> dict[str, str]:
    """Проверка доступности сервиса. Возвращает статус и версию."""
    return {"status": "ok", "version": CONFIG.APP_VERSION}


@router.get("/health")
async def health_check(request: Request, response: Response, health: HealthSvc) -> HealthResponse:
    """Готовность сервиса принимать запросы. Возвращает 503, если сервис недоступен или завершает работу."""
    shutdown_event = getattr(request.app.state, "shutdown_event", None)
    if shutdown_event and shutdown_event.is_set():
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(status=HealthStatusEnum.SHUTTING_DOWN, accepting_requests=False)

    snapshot = await health.snapshot()
    if not snapshot.accepting_requests:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return snapshot


@router.get("/health/drain", include_in_schema=False)
async def drain(request: Request, response: Response) -> dict[str, str]:
    if not presents_drain_token(request):
        response.status_code = status.HTTP_404_NOT_FOUND
        return {"status": "not_found"}

    manager = getattr(request.app.state, "shutdown_manager", None)
    if manager is not None:
        await manager.graceful_shutdown()
    return {"status": "drained"}
