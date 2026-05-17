import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute

from src.api.analytics import router as analytics_router
from src.api.api_keys import router as api_keys_router
from src.api.assistants import router as assistants_router
from src.api.auth import router as auth_router
from src.api.billing import router as billing_router
from src.api.calls import router as calls_router
from src.api.campaigns import router as campaigns_router
from src.api.compliance import router as compliance_router
from src.api.contact import router as contact_router
from src.api.health import router as health_router
from src.api.integration_webhooks import router as integration_webhooks_router
from src.api.integrations import router as integrations_router
from src.api.knowledge import router as knowledge_router
from src.api.live import router as live_router
from src.api.notification_webhooks import router as notification_webhooks_router
from src.api.notifications import router as notifications_router
from src.api.payment_webhook import router as payment_webhook_router
from src.api.phone_numbers import router as phone_numbers_router
from src.api.playground import router as playground_router
from src.api.roles import router as roles_router
from src.api.testing import router as testing_router
from src.api.users import router as users_router
from src.api.webhook import router as webhook_router
from src.api.website_knowledge import router as website_knowledge_router
from src.api.workspaces import router as workspaces_router
from src.config import CONFIG
from src.enums.common import EnvironmentEnum
from src.handlers.shutdown import ShutdownManager
from src.infrastructure.db import async_session_maker
from src.infrastructure.numbers.factory import close_voximplant_http_client
from src.infrastructure.openrouter import close_openrouter_client
from src.infrastructure.qdrant import close_qdrant_client
from src.infrastructure.redis import close_redis_pool
from src.infrastructure.storage import init_storage
from src.infrastructure.twilio import close_twilio_client
from src.logging_config import setup_logging
from src.middleware import RequestIDMiddleware, setup_exception_handlers
from src.services.demo import ensure_demo_assistant
from src.services.live import LiveConnectionManager
from src.services.plan_catalog import reconcile_plan_catalog
from src.taskiq import broker

setup_logging()

logger = logging.getLogger(__name__)

shutdown_event = asyncio.Event()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    if not broker.is_worker_process:
        await broker.startup()

    await init_storage()

    if not broker.is_worker_process:
        await reconcile_plan_catalog()

    if not broker.is_worker_process:
        app.state.demo_assistant = await ensure_demo_assistant()
    else:
        app.state.demo_assistant = None

    live_manager = LiveConnectionManager()
    await live_manager.start()

    shutdown_manager = ShutdownManager(shutdown_event, async_session_maker)

    app.state.live_manager = live_manager
    app.state.shutdown_manager = shutdown_manager
    app.state.shutdown_event = shutdown_event

    yield

    await shutdown_manager.graceful_shutdown()
    await live_manager.stop()

    await close_redis_pool()
    await close_openrouter_client()
    await close_twilio_client()
    await close_qdrant_client()
    await close_voximplant_http_client()

    if not broker.is_worker_process:
        await broker.shutdown()

    logger.info("Application shutdown complete")


def _operation_id(route: APIRoute) -> str:
    # FastAPI's default (name_path_method) makes ugly SDK names.
    return route.name


app = FastAPI(
    title="аллоя API",
    description=(
        "REST API платформы голосовых ИИ-ассистентов «Аллоя». Позволяет управлять "
        "ассистентами, номерами, звонками и кампаниями, загружать базу знаний, "
        "подключать интеграции, получать аналитику и управлять биллингом. "
        "Аутентификация — по API-ключу в заголовке `X-API-Key` или по JWT в "
        "`Authorization: Bearer <token>`."
    ),
    version="1.0.0",
    swagger_ui_parameters={"defaultModelsExpandDepth": -1},
    debug=CONFIG.DEBUG,
    lifespan=lifespan,
    generate_unique_id_function=_operation_id,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CONFIG.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    expose_headers=["X-Request-ID", "X-RateLimit-Limit", "X-RateLimit-Window"],
)

app.add_middleware(RequestIDMiddleware)

setup_exception_handlers(app)

app.include_router(health_router, include_in_schema=False)

api_router = APIRouter(prefix="/api")
api_router.include_router(auth_router)
api_router.include_router(api_keys_router)
api_router.include_router(users_router)
api_router.include_router(workspaces_router)
api_router.include_router(campaigns_router)
api_router.include_router(assistants_router)
api_router.include_router(roles_router)
api_router.include_router(calls_router)
api_router.include_router(website_knowledge_router)
api_router.include_router(knowledge_router)
api_router.include_router(integrations_router)
api_router.include_router(phone_numbers_router)
api_router.include_router(webhook_router, include_in_schema=False)
api_router.include_router(analytics_router)
api_router.include_router(billing_router)
api_router.include_router(payment_webhook_router, include_in_schema=False)
api_router.include_router(notifications_router)
api_router.include_router(compliance_router)
api_router.include_router(contact_router)
api_router.include_router(notification_webhooks_router, include_in_schema=False)
api_router.include_router(integration_webhooks_router, include_in_schema=False)
api_router.include_router(playground_router, include_in_schema=False)
api_router.include_router(live_router, include_in_schema=False)
if CONFIG.ENVIRONMENT != EnvironmentEnum.PROD:
    api_router.include_router(testing_router, include_in_schema=False)

app.include_router(api_router)
